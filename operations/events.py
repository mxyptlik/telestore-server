from django.utils import timezone
from .models import PlatformEvent, AccountActivity


def record_file_completion(file, *, source='web', operation_id=None, original_bytes=None):
    """Called only after provider success and committed file finalization.

    Jobs use logical operation UUIDs. Legacy synchronous paths without a stable
    operation identity deduplicate by stored-file PK (a documented limitation).
    Backup replication and restoration never call this collector.
    """
    return PlatformEvent.objects.get_or_create(
        dedup_key=f'upload-success:job:{operation_id}' if operation_id else f'upload-success:legacy-file:{file.pk}',
        defaults={'event_type': 'upload_completed', 'account_id': file.uploader_id,
                  'bytes': max(0, file.size_bytes if original_bytes is None else original_bytes), 'source': source},
    )[0]


def record_upload_completion(job):
    if job.status == 'success' and job.stored_file_id:
        return record_file_completion(job.stored_file, source='sdk' if job.api_key_id else 'web',
                                      operation_id=job.operation_id, original_bytes=job.size_bytes)
    return None


def record_activity(account, source):
    if account.is_active and not account.is_staff and not account.is_superuser:
        AccountActivity.objects.update_or_create(account=account, defaults={'last_seen_at': timezone.now(), 'source': source})
