"""Optional per-user storage quota (UPLOAD_USER_QUOTA_BYTES; 0 = unlimited).

Usage counts live and trashed files (trash is restorable, so it still uses
storage) plus the declared size of unfinished upload receipts.
"""
from django.conf import settings
from django.db.models import Sum
from django.http import JsonResponse

from core.models import ResumableUpload, StoredFile


def quota_bytes() -> int:
    return int(getattr(settings, 'UPLOAD_USER_QUOTA_BYTES', 0) or 0)


def stored_bytes(user) -> int:
    return StoredFile.all_objects.filter(uploader=user, purged_at__isnull=True).aggregate(
        total=Sum('size_bytes'))['total'] or 0


def reserved_bytes(user) -> int:
    return ResumableUpload.objects.filter(
        user=user, upload_job__isnull=True,
        status__in=[ResumableUpload.STATUS_RECEIVING, ResumableUpload.STATUS_FINALIZING],
    ).aggregate(total=Sum('expected_size_bytes'))['total'] or 0


def quota_rejection(user, size):
    """None when the upload fits, else a 413 response that explains the limit."""
    quota = quota_bytes()
    if not quota:
        return None
    used = stored_bytes(user) + reserved_bytes(user)
    if used + size <= quota:
        return None
    return JsonResponse({
        'status': 'error', 'code': 'storage_quota_exceeded',
        'error': (f'This upload needs {size:,} bytes but your storage quota has '
                  f'{max(0, quota - used):,} of {quota:,} bytes left. Delete files or empty the trash to make room.'),
        'quota_bytes': quota, 'used_bytes': used,
    }, status=413)
