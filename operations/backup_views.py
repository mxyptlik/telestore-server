"""Owner controls for existing replica backup jobs; no provider data is returned."""
from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import JsonResponse

from core.features import disabled_response, enabled
from core.models import BackupRun


def run_payload(run):
    return {
        'id': str(run.pk), 'created_at': run.created_at.isoformat(),
        'finished_at': run.finished_at.isoformat() if run.finished_at else None,
        'status': run.status, 'succeeded': run.succeeded,
        'failed': run.failed, 'skipped': run.skipped,
        'needs_attention': bool(run.error or run.failed),
    }


def backups(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Sign in required.'}, status=401)
    if not request.user.is_active or not request.user.is_superuser:
        return JsonResponse({'error': 'Owner access required.'}, status=403)
    if request.method not in ('GET', 'POST'):
        response = JsonResponse({'error': 'Use GET or POST.'}, status=405)
        response['Allow'] = 'GET, POST'
        return response
    if request.method == 'GET':
        return JsonResponse({
            'enabled': enabled('backup_jobs') and enabled('backup_trigger'),
            'active': BackupRun.objects.filter(status__in=('pending', 'processing')).exists(),
            'runs': [run_payload(run) for run in BackupRun.objects.order_by('-created_at')[:20]],
        })
    from files.views import csrf_check_failed
    if csrf_check_failed(request):
        return JsonResponse({'error': 'CSRF verification failed.'}, status=403)
    for feature in ('backup_trigger', 'backup_jobs'):
        if not enabled(feature):
            return disabled_response(feature)
    with transaction.atomic():
        # Every owner-console submit locks the same stable row, even with no runs.
        # Locking only existing pending runs would leave the first-run race open.
        get_user_model().objects.select_for_update().order_by('pk').first()
        active = BackupRun.objects.filter(status__in=('pending', 'processing')).first()
        if active:
            return JsonResponse({'error': 'A backup is already queued or running.',
                                 'run': run_payload(active)}, status=409)
        run = BackupRun.objects.create()
    from core.tasks import run_replica_backup
    try:
        run_replica_backup.delay(str(run.pk))
    except Exception:
        # A publish timeout can occur after delivery. Keep pending to block retries.
        run.error = 'Dispatch outcome uncertain. Inspect worker/run status before resubmitting.'
        run.save(update_fields=['error'])
        return JsonResponse({'error': 'Backup delivery could not be confirmed. Refresh its status before trying again.',
                             'run': run_payload(run)}, status=503)
    return JsonResponse({'run': run_payload(run)}, status=202)
