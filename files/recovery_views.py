import secrets
from functools import wraps

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from core.features import enabled, disabled_response
from core.models import StoredFile, BackupRun
from core import recovery
from core.access import has_permission


def authorized(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        from files.views import get_api_key_from_request, csrf_check_failed
        if request.headers.get('x-api-key'):
            key = get_api_key_from_request(request)
            if not key:
                return JsonResponse({'error': 'Invalid API key'}, status=401)
            request.recovery_user = key.user
        elif request.user.is_authenticated:
            if request.method != 'GET' and csrf_check_failed(request):
                return JsonResponse({'error': 'CSRF verification failed'}, status=403)
            request.recovery_user = request.user
        else:
            return JsonResponse({'error': 'Authentication required'}, status=401)
        try:
            return view(request, *args, **kwargs)
        except PermissionError as exc:
            return JsonResponse({'error': str(exc)}, status=403)
        except recovery.RecoveryConflict as exc:
            return JsonResponse({'error': str(exc), 'code': 'recovery_conflict'}, status=409)
        except Exception as exc:
            from django.http import Http404
            if isinstance(exc, Http404):
                raise
            import logging
            logging.getLogger(__name__).exception('Recovery operation failed')
            return JsonResponse({'error': 'Storage operation failed; inspect recovery status before retrying.'}, status=502)
    return wrapped


def owned(request, file_id, admin=False):
    files = StoredFile.all_objects.all()
    if not (admin and has_permission(request.recovery_user, 'files.restore_any')):
        files = files.filter(uploader=request.recovery_user)
    return get_object_or_404(files, file_id=file_id)


def metadata(file):
    return {'file_id': file.file_id, 'original_filename': file.original_filename,
            'display_name': file.display_name or file.original_filename,
            'size_bytes': file.size_bytes, 'deleted_at': file.deleted_at,
            'recoverable_until': file.recoverable_until, 'purged_at': file.purged_at,
            'owner_can_restore': bool(file.deleted_at and not file.purged_at and
                                      file.recoverable_until > timezone.now()),
            'admin_only': bool(file.deleted_at and file.recoverable_until <= timezone.now()),
            'retained_after_expiry': settings.BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY,
            'can_permanently_delete': bool(enabled('file_deletion') and file.deleted_at and
                file.recoverable_until and file.recoverable_until <= timezone.now() and
                not file.purged_at and not settings.BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY)}


@authorized
def delete_owned_file(request, file_id):
    file = owned(request, file_id)
    file = recovery.soft_delete(file.pk, request.recovery_user.pk)
    return JsonResponse({'status': 'success', 'message': 'File moved to recycle bin.', **metadata(file)})


@csrf_exempt
@require_http_methods(['GET'])
@authorized
def trash(request):
    files = StoredFile.all_objects.filter(uploader=request.recovery_user, deleted_at__isnull=False, purged_at__isnull=True)
    try:
        after = max(0, int(request.GET.get('after', 0)))
    except ValueError:
        return JsonResponse({'error': 'Invalid cursor'}, status=400)
    page = list(files.filter(pk__gt=after).order_by('pk')[:101])
    return JsonResponse({'files': [metadata(f) for f in page[:100]],
                         'next_cursor': page[99].pk if len(page) > 100 else None})


@csrf_exempt
@require_http_methods(['POST'])
@authorized
def restore_file(request, file_id):
    file = recovery.restore(owned(request, file_id, admin=True).pk, request.recovery_user)
    from files.views import build_file_payload
    return JsonResponse({'status': 'success', **build_file_payload(file, request)})


@csrf_exempt
@require_http_methods(['DELETE'])
@authorized
def permanently_delete_file(request, file_id):
    if not enabled('file_deletion'):
        return disabled_response('file_deletion')
    file = owned(request, file_id)
    recovery.purge(file.pk, actor=request.recovery_user.pk)
    return JsonResponse({'status': 'success', 'file_id': file.file_id})


@csrf_exempt
@require_http_methods(['GET'])
@authorized
def replicas(request, file_id):
    file = owned(request, file_id)
    rows = list(file.replicas.values('id', 'generation', 'status', 'verified_at', 'suppressed'))
    return JsonResponse({**metadata(file), 'replicas': rows})


@csrf_exempt
@require_http_methods(['DELETE'])
@authorized
def delete_replica(request, file_id, replica_id):
    file = owned(request, file_id)
    get_object_or_404(file.replicas, pk=replica_id)
    recovery.remove_replica(file.pk, replica_id, request.recovery_user)
    return JsonResponse({'status': 'success'})


def staff_or_token(request):
    from files.views import csrf_check_failed
    expected = settings.INTERNAL_BACKUP_TOKEN
    supplied = request.headers.get('x-internal-token', '')
    if expected and secrets.compare_digest(expected, supplied):
        return True
    return (has_permission(request.user, 'backups.read' if request.method == 'GET' else 'backups.run') and
            (request.method == 'GET' or not csrf_check_failed(request)))


def trigger_backup(request):
    if not staff_or_token(request):
        return JsonResponse({'error': 'Backup access denied'}, status=403)
    if not enabled('backup_jobs'):
        return disabled_response('backup_jobs')
    from core.tasks import run_replica_backup
    run = BackupRun.objects.create()
    try:
        run_replica_backup.delay(str(run.pk))
    except Exception:
        # Publishing may have succeeded; leave a pending run for explicit inspection.
        run.error = 'Dispatch outcome uncertain. Check worker/run status before resubmitting.'
        run.save(update_fields=['error'])
        return JsonResponse({'error': run.error, 'run_id': str(run.pk)}, status=503)
    return JsonResponse({'status': 'pending', 'run_id': str(run.pk)}, status=202)


@require_http_methods(['GET'])
def backup_status(request, run_id):
    if not staff_or_token(request):
        return JsonResponse({'error': 'Backup access denied'}, status=403)
    run = get_object_or_404(BackupRun, pk=run_id)
    return JsonResponse({'run_id': str(run.pk), 'status': run.status, 'succeeded': run.succeeded,
                         'failed': run.failed, 'skipped': run.skipped, 'error': run.error})
