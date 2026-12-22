"""Owner-only platform read APIs. Missing collectors never become fake zeros."""
from datetime import timedelta, timezone as dt_timezone
from functools import wraps
from django.contrib.auth import get_user_model
from django.db import connection, IntegrityError
from django.conf import settings
from django.db.models import Count, Sum, Q
from django.db.models.functions import TruncDate
from django.http import JsonResponse
from django.utils import timezone
from core.models import StoredFile, StoredFilePart, UploadJob, UploadAttempt, WorkerRegistration, OperationalAlert, BackupRun, RecoveryEvent
from .models import AccountActivity, CollectionCoverage, PlatformEvent, RequestMinute, CommandReceipt, WorkerHeartbeat, StreamMinute


def owner_read(fn):
    @wraps(fn)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'error': 'Sign in required.'}, status=401)
        if not request.user.is_active or not request.user.is_superuser:
            return JsonResponse({'error': 'Owner access required.'}, status=403)
        if request.method != 'GET':
            response = JsonResponse({'error': 'Use GET.'}, status=405)
            response['Allow'] = 'GET'
            return response
        try:
            days = int(request.GET.get('days', '7'))
            if days not in (1, 7, 30, 90):
                raise ValueError()
        except (ValueError, TypeError):
            return JsonResponse({'error': 'days must be 1, 7, 30 or 90.'}, status=400)
        request.ops_now = timezone.now()
        request.ops_start = request.ops_now - timedelta(days=days)
        request.ops_days = days
        return fn(request, *args, **kwargs)
    return wrapped


def meta(request):
    coverage = CollectionCoverage.objects.filter(name='platform').first()
    return {'observed_at': request.ops_now.isoformat(), 'data_through': request.ops_now.isoformat(),
            'coverage_start': coverage.started_at.isoformat() if coverage else None,
            'interval': {'from': request.ops_start.isoformat(), 'to': request.ops_now.isoformat(),
                         'timezone': 'UTC', 'days': request.ops_days},
            'stale_after_seconds': 60, 'definition_version': 1}


def metric(value, unit='count', status='available', **extra):
    return {'value': value, 'unit': unit, 'status': status, **extra}


def collected(request, value, unit='count', collector='platform'):
    coverage = CollectionCoverage.objects.filter(name=collector).first()
    if not coverage:
        return metric(None, unit, 'not_collected')
    return metric(value, unit, 'partial' if coverage.started_at > request.ops_start else 'available')


def customers():
    return get_user_model().objects.filter(is_staff=False, is_superuser=False)


def stream_summary(request):
    rows = StreamMinute.objects.filter(minute__gte=request.ops_start, minute__lte=request.ops_now)
    sum_fields = {'completed': Sum('completed'), 'aborted': Sum('aborted'), 'failed': Sum('failed'),
                  'bytes': Sum('server_yielded_bytes')}
    totals = rows.aggregate(**sum_fields)
    full = rows.filter(mode='download', is_range=False).aggregate(n=Sum('completed'))['n'] or 0
    ranges = rows.filter(mode='download', is_range=True).aggregate(n=Sum('completed'))['n'] or 0
    source_rows = {row['source']: row for row in rows.values('source').annotate(**sum_fields)}
    coverage = CollectionCoverage.objects.filter(name='streams').first()
    return {'coverage_start': coverage.started_at.isoformat() if coverage else None,
        'metrics': {'downloads': collected(request, full, collector='streams'),
            'download_ranges_completed': collected(request, ranges, collector='streams'),
            'server_yielded_bytes': collected(request, totals['bytes'] or 0, 'bytes', collector='streams'),
            'streams_completed': collected(request, totals['completed'] or 0, collector='streams'),
            'streams_aborted': collected(request, totals['aborted'] or 0, collector='streams'),
            'streams_failed': collected(request, totals['failed'] or 0, collector='streams')},
        'by_source': [{'source': source, **{field: (source_rows.get(source, {}).get(field) or 0) if coverage else None
                      for field in ('completed', 'aborted', 'failed', 'bytes')}} for source in ('web', 'sdk', 'share')],
        'definition': 'Finalized application streams only. Bytes were yielded to the HTTP server; client receipt is not proven. Full downloads exclude range requests and inline views.'}


@owner_read
def overview(request):
    files = StoredFile.objects.filter(uploader__is_staff=False, uploader__is_superuser=False)
    events = PlatformEvent.objects.filter(event_type='upload_completed', account__is_staff=False,
                                           account__is_superuser=False, occurred_at__gte=request.ops_start,
                                           occurred_at__lte=request.ops_now)
    completed = events.aggregate(count=Count('id'), bytes=Sum('bytes'))
    req = RequestMinute.objects.filter(minute__gte=request.ops_start, minute__lte=request.ops_now)
    totals = req.aggregate(count=Sum('count'), ms=Sum('total_ms'))
    requests = totals['count'] or 0
    streams = stream_summary(request)
    metrics = {
        'accounts_total': metric(get_user_model().objects.count()),
        'customer_accounts': metric(customers().count()),
        'signups': metric(customers().filter(date_joined__gte=request.ops_start, date_joined__lte=request.ops_now).count()),
        'stored_files': metric(files.count()),
        'stored_bytes': metric(files.aggregate(bytes=Sum('size_bytes'))['bytes'] or 0, 'bytes'),
        'trash_files': metric(StoredFile.all_objects.filter(deleted_at__isnull=False, purged_at__isnull=True,
                                uploader__is_staff=False, uploader__is_superuser=False).count()),
        'processed_files': collected(request, completed['count']),
        'processed_bytes': collected(request, completed['bytes'] or 0, 'bytes'),
        'requests': collected(request, requests, collector='requests'),
        'server_errors': collected(request, req.filter(status_family=5).aggregate(n=Sum('count'))['n'] or 0, collector='requests'),
        'mean_response_ms': collected(request, round(totals['ms'] / requests, 1) if requests else None, 'milliseconds', collector='requests'),
        'egress_bytes': metric(None, 'bytes', 'not_collected'),
        'online_now': metric(None, status='not_collected'),
        'latency_p95_ms': metric(None, 'milliseconds', 'not_collected'),
    }
    for days in (1, 7, 30):
        active = AccountActivity.objects.filter(last_seen_at__gte=request.ops_now - timedelta(days=days),
                    account__is_staff=False, account__is_superuser=False).count()
        value = collected(request, active)
        coverage = CollectionCoverage.objects.filter(name='platform').first()
        if coverage and coverage.started_at > request.ops_now - timedelta(days=days):
            value['status'] = 'partial'
        metrics[f'active_users_{days}d'] = value
    metrics.update(streams['metrics'])
    states = dict(UploadJob.objects.values('status').annotate(n=Count('id')).values_list('status', 'n'))
    return JsonResponse({**meta(request), 'metrics': metrics, 'streams': streams, 'jobs': {state: states.get(state, 0)
        for state in ('pending', 'processing', 'failed', 'success')},
        'notes': ['Customer counts exclude staff and superusers.',
                  'Activity is the latest qualifying authenticated action per account; polling is excluded.',
                  'Request latency measures response creation, not completed streaming delivery.',
                  'Completion history begins at collection coverage; legacy synchronous uploads deduplicate by stored-file identity.']})


@owner_read
def downloads(request):
    return JsonResponse({**meta(request), **stream_summary(request)})


@owner_read
def timeseries(request):
    selected = request.GET.get('metric', 'signups')
    if selected not in ('signups', 'processed_files', 'processed_bytes'):
        return JsonResponse({'error': 'Unsupported metric.'}, status=400)
    if selected == 'signups':
        rows = customers().filter(date_joined__gte=request.ops_start, date_joined__lte=request.ops_now).annotate(
            day=TruncDate('date_joined', tzinfo=dt_timezone.utc)).values('day').annotate(value=Count('id'))
    else:
        rows = PlatformEvent.objects.filter(event_type='upload_completed', account__is_staff=False,
                      account__is_superuser=False, occurred_at__gte=request.ops_start,
                      occurred_at__lte=request.ops_now).annotate(day=TruncDate('occurred_at', tzinfo=dt_timezone.utc)).values('day').annotate(
                          value=Sum('bytes') if selected == 'processed_bytes' else Count('id'))
    values = {row['day']: row['value'] for row in rows}
    coverage = CollectionCoverage.objects.filter(name='platform').first()
    buckets = []
    day = request.ops_start.date()
    while day <= request.ops_now.date():
        status = 'available'
        if selected != 'signups' and (not coverage or day < coverage.started_at.date()):
            status = 'not_collected'
        buckets.append({'date': day.isoformat(), 'value': None if status == 'not_collected' else values.get(day, 0),
                        'status': status, 'partial': day in (request.ops_start.date(), request.ops_now.date()) or
                        bool(selected != 'signups' and coverage and day == coverage.started_at.date())})
        day += timedelta(days=1)
    return JsonResponse({**meta(request), 'metric': selected, 'buckets': buckets})


@owner_read
def users(request):
    try:
        page = max(1, min(100000, int(request.GET.get('page', 1))))
    except ValueError:
        return JsonResponse({'error': 'Invalid page.'}, status=400)
    qs = get_user_model().objects.all().order_by('-date_joined', '-pk')
    search = request.GET.get('q', '').strip()[:100]
    if search:
        qs = qs.filter(Q(username__icontains=search) | Q(email__icontains=search))
    total = qs.count()
    accounts = list(qs[(page - 1) * 25:page * 25])
    ids = [u.pk for u in accounts]
    activity = dict(AccountActivity.objects.filter(account_id__in=ids).values_list('account_id', 'last_seen_at'))
    storage = {v['uploader']: v for v in StoredFile.objects.filter(uploader_id__in=ids).values('uploader').annotate(
        file_count=Count('id'), size=Sum('size_bytes'))}
    return JsonResponse({**meta(request), 'page': page, 'page_size': 25, 'total': total, 'results': [
        {'id': u.pk, 'username': u.username, 'email': u.email, 'is_active': u.is_active,
         'role': 'owner' if u.is_superuser else 'staff' if u.is_staff else 'customer',
         'date_joined': u.date_joined.isoformat(), 'last_activity_at': activity[u.pk].isoformat() if u.pk in activity else None,
         'stored_files': storage.get(u.pk, {}).get('file_count', 0), 'stored_bytes': storage.get(u.pk, {}).get('size', 0)} for u in accounts]})


@owner_read
def uploads(request):
    jobs = UploadJob.objects.filter(created_at__gte=request.ops_start, created_at__lte=request.ops_now)
    oldest = UploadJob.objects.filter(status='pending').order_by('created_at').values_list('created_at', flat=True).first()
    return JsonResponse({**meta(request), 'accepted_jobs': jobs.count(),
        'accepted_bytes': jobs.aggregate(n=Sum('size_bytes'))['n'] or 0,
        'cohort_states': list(jobs.values('status').annotate(count=Count('id'))),
        'attempts': UploadAttempt.objects.filter(created_at__gte=request.ops_start, created_at__lte=request.ops_now).count(),
        'oldest_pending_seconds': max(0, int((request.ops_now - oldest).total_seconds())) if oldest else None,
        'review_required': UploadJob.objects.filter(phase='review_required').count(),
        'notes': ['Accepted jobs counts durable asynchronous jobs, not resumable chunks or legacy synchronous requests.']})


@owner_read
def services(request):
    # No provider requests, process shells or unbounded remote inspection.
    with connection.cursor() as cursor:
        cursor.execute('SELECT 1')
        database_ok = cursor.fetchone()[0] == 1
    workers = WorkerRegistration.objects.all()
    active = workers.filter(state=WorkerRegistration.STATE_ACTIVE,
                            last_heartbeat_at__gte=request.ops_now - timedelta(seconds=120))
    last = workers.order_by('-last_heartbeat_at').values_list('last_heartbeat_at', flat=True).first()
    latest_backup = BackupRun.objects.order_by('-created_at').first()
    evidence = []
    queues = sorted({getattr(settings, 'CELERY_TASK_DEFAULT_QUEUE', 'celery'),
                     getattr(settings, 'TELEGRAM_SESSION_QUEUE', 'telegram-session')})
    for queue in queues:
        pulse = WorkerHeartbeat.objects.filter(queue=queue).first()
        fresh = pulse and pulse.observed_at >= request.ops_now - timedelta(seconds=120)
        evidence.append({'name': f'Queue · {queue}', 'status': 'healthy' if fresh else 'stale' if pulse else 'not_collected',
            'detail': 'A worker consumed the scheduled heartbeat task. This does not prove all workers are healthy.' if pulse else 'No scheduled queue heartbeat received.',
            'observed_at': pulse.observed_at.isoformat() if pulse else None})
    return JsonResponse({**meta(request), 'services': [
        {'name': 'Application', 'status': 'healthy', 'detail': 'This authenticated request completed.', 'observed_at': request.ops_now.isoformat()},
        {'name': 'Database', 'status': 'healthy' if database_ok else 'unavailable', 'detail': 'SELECT 1', 'observed_at': request.ops_now.isoformat()},
        {'name': 'Upload workers', 'status': 'healthy' if active.exists() else 'stale' if workers.exists() else 'not_collected',
         'detail': f'{active.count()} registrations with a heartbeat in the last 120 seconds; heartbeat evidence only.',
         'observed_at': last.isoformat() if last else None},
        {'name': 'Broker', 'status': 'not_collected', 'detail': 'Independent broker probe is not installed.', 'observed_at': None},
        {'name': 'Storage provider', 'status': 'not_collected', 'detail': 'No live provider probe. Upload outcomes are available separately.', 'observed_at': None},
        {'name': 'Backups', 'status': 'recorded' if latest_backup else 'not_collected',
         'detail': f'Latest run: {latest_backup.status}' if latest_backup else 'No backup run recorded.',
         'observed_at': latest_backup.finished_at.isoformat() if latest_backup and latest_backup.finished_at else None},
    ] + evidence, 'controls': ['retry_confirmed_failed_upload']})


@owner_read
def incidents(request):
    # Detail/error text may contain provider URLs. Return only typed evidence.
    alerts = OperationalAlert.objects.filter(resolved_at__isnull=True).order_by('-last_seen_at')[:50]
    return JsonResponse({**meta(request), 'results': [{'id': a.pk, 'code': a.alert_code,
        'severity': a.severity, 'occurrences': a.occurrence_count, 'last_seen_at': a.last_seen_at.isoformat(),
        'delivered_at': a.delivered_at.isoformat() if a.delivered_at else None} for a in alerts],
        'collection': 'existing_operational_alerts', 'controls': []})


@owner_read
def audit(request):
    return JsonResponse({**meta(request), 'results': [{'id': e.pk, 'action': e.action,
        'actor_id': e.actor_id_value, 'file_id': e.file_id, 'created_at': e.created_at.isoformat()}
        for e in RecoveryEvent.objects.order_by('-created_at')[:50]],
        'commands': [command_payload(command) for command in CommandReceipt.objects.select_related('part').order_by('-created_at')[:50]],
        'scope': 'Recovery actions and owner upload-retry commands.'})


@owner_read
def failed_uploads(request):
    from .commands import retry_blocker
    jobs = UploadJob.objects.filter(status='failed').select_related('current_attempt', 'staged_object').order_by('-updated_at')[:25]
    items = []
    for job in jobs:
        blocker = retry_blocker(job)
        items.append({'id': job.pk, 'filename': job.original_filename, 'size_bytes': job.size_bytes,
            'phase': job.phase, 'state_version': job.state_version, 'reason_code': job.reason_code,
            'retry_available': blocker is None, 'retry_blocker': blocker, 'updated_at': job.updated_at.isoformat()})
    return JsonResponse({**meta(request), 'results': items})


@owner_read
def parked_parts(request):
    from files.parts.pipeline import upload_part_count
    from .commands import parked_parts as parked, part_reason_code, part_retry_blocker, part_version
    items = []
    for part in parked().order_by('-updated_at')[:25]:
        blocker = part_retry_blocker(part)
        items.append({'id': part.pk, 'upload_id': str(part.upload_id), 'filename': part.upload.original_filename,
            'part_number': part.index + 1, 'part_count': upload_part_count(part.upload), 'size_bytes': part.size,
            'attempts': part.attempts, 'reason_code': part_reason_code(part), 'state_version': part_version(part),
            'retry_available': blocker is None, 'retry_blocker': blocker, 'updated_at': part.updated_at.isoformat()})
    return JsonResponse({**meta(request), 'results': items})


def owner_command(fn):
    @wraps(fn)
    def wrapped(request):
        if not request.user.is_authenticated:
            return JsonResponse({'error': 'Sign in required.'}, status=401)
        if not request.user.is_active or not request.user.is_superuser:
            return JsonResponse({'error': 'Owner access required.'}, status=403)
        if request.method != 'POST':
            response = JsonResponse({'error': 'Use POST.'}, status=405)
            response['Allow'] = 'POST'
            return response
        import json
        try:
            if len(request.body) > 2048:
                raise ValueError()
            payload = json.loads(request.body)
            if not isinstance(payload, dict):
                raise ValueError()
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({'error': 'A JSON object up to 2 KiB is required.'}, status=400)
        return fn(request, payload)
    return wrapped


def command_payload(receipt):
    target = {'action': 'retry_upload', 'job_id': receipt.job_id} if receipt.part_id is None else {
        'action': 'retry_part', 'job_id': None, 'part_id': receipt.part_id, 'part_number': receipt.part.index + 1}
    return {'id': str(receipt.pk), **target,
        'expected_version': receipt.expected_version, 'reason': receipt.reason, 'status': receipt.status,
        'actor_id': receipt.actor_id, 'created_at': receipt.created_at.isoformat(),
        'executed_at': receipt.executed_at.isoformat() if receipt.executed_at else None,
        'expires_at': (receipt.created_at + timedelta(minutes=5)).isoformat(),
        'result': receipt.result, 'outcome_code': receipt.outcome_code}


@owner_command
def retry_preview(request, payload):
    from .commands import preview_retry, CommandConflict
    reason = payload.get('reason', '')
    job_id, version = payload.get('job_id'), payload.get('state_version')
    if type(job_id) is not int or type(version) is not int or job_id <= 0 or version <= 0 or not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 200:
        return JsonResponse({'error': 'Provide job_id, state_version and a reason of 5–200 characters.'}, status=400)
    try:
        receipt = preview_retry(request.user, job_id=job_id, expected_version=version, reason=reason.strip())
    except UploadJob.DoesNotExist:
        return JsonResponse({'error': 'Upload not found.'}, status=404)
    except CommandConflict as exc:
        return JsonResponse({'error': str(exc), 'code': 'retry_not_eligible'}, status=409)
    return JsonResponse({'command': command_payload(receipt), 'effect': 'Queue one new attempt through the durable upload outbox.'})


@owner_command
def part_retry_preview(request, payload):
    from .commands import preview_part_retry, CommandConflict
    reason = payload.get('reason', '')
    part_id, version = payload.get('part_id'), payload.get('state_version')
    if (type(part_id) is not int or type(version) is not int or not 0 < part_id < 2 ** 63 or not 0 < version < 2 ** 63
            or not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 200):
        return JsonResponse({'error': 'Provide part_id, state_version and a reason of 5–200 characters.'}, status=400)
    try:
        receipt = preview_part_retry(request.user, part_id=part_id, expected_version=version, reason=reason.strip())
    except StoredFilePart.DoesNotExist:
        return JsonResponse({'error': 'Part not found.'}, status=404)
    except CommandConflict as exc:
        return JsonResponse({'error': str(exc), 'code': 'retry_not_eligible'}, status=409)
    return JsonResponse({'command': command_payload(receipt), 'effect': 'Give this part a fresh set of attempts.'})


@owner_command
def retry_execute(request, payload):
    from .commands import execute_retry
    return run_command(request, payload, execute_retry, 'Upload')


@owner_command
def part_retry_execute(request, payload):
    from .commands import execute_part_retry
    return run_command(request, payload, execute_part_retry, 'Part')


def run_command(request, payload, execute, subject):
    from .commands import CommandConflict
    from core.upload_execution import StaleUploadState, InvalidUploadTransition
    receipt_id, key = payload.get('preview_id'), payload.get('idempotency_key')
    try:
        import uuid
        receipt_id = uuid.UUID(str(receipt_id))
        uuid.UUID(str(key))
        if not isinstance(key, str) or len(key) > 64:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        return JsonResponse({'error': 'Valid preview_id and UUID idempotency_key are required.'}, status=400)
    try:
        receipt = execute(request.user, receipt_id=receipt_id, idempotency_key=key)
    except CommandReceipt.DoesNotExist:
        return JsonResponse({'error': 'Preview not found.'}, status=404)
    except (CommandConflict, StaleUploadState, InvalidUploadTransition, IntegrityError) as exc:
        CommandReceipt.objects.filter(pk=receipt_id, actor=request.user, status='previewed').update(
            status='conflict', outcome_code='state_or_eligibility_changed')
        message = str(exc) if isinstance(exc, CommandConflict) else f'{subject} changed. Refresh and preview again.'
        return JsonResponse({'error': message, 'code': 'command_conflict'}, status=409)
    return JsonResponse({'command': command_payload(receipt)}, status=202)


@owner_read
def command_status(request, receipt_id):
    receipt = CommandReceipt.objects.filter(pk=receipt_id).first()
    if not receipt:
        return JsonResponse({'error': 'Command not found.'}, status=404)
    return JsonResponse({**meta(request), 'command': command_payload(receipt)})
