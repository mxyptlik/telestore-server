"""Celery tasks for split uploads (Stage 2). Bodies live in files/parts/."""
import logging

from celery import shared_task
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)


@shared_task
def pump_split_upload_task(upload_id):
    from files.parts.pipeline import pump
    return pump(upload_id)


@shared_task
def transfer_part_task(part_id):
    from files.parts.pipeline import schedule_pump, transfer_part
    from core.models import StoredFilePart
    outcome = transfer_part(part_id)
    upload_id = StoredFilePart.objects.filter(pk=part_id).values_list('upload_id', flat=True).first()
    if upload_id and outcome != 'not_claimed':
        schedule_pump(upload_id)
    return outcome


@shared_task
def sweep_split_uploads(limit=100):
    """Periodic safety net: expire receipts, recover leases, continue stuck uploads, delete orphans."""
    from core.models import ResumableUpload, StoredFilePart
    from files.parts.pipeline import ACTIVE, ENDED, delete_orphans, pump

    now = timezone.now()
    receipts = ResumableUpload.objects.filter(chunk_mode=ResumableUpload.MODE_SPLIT)
    # An abandoned receiving receipt expires; a finalizing one never does (it needs no client).
    receipts.filter(status=ResumableUpload.STATUS_RECEIVING, expires_at__lte=now).update(
        status=ResumableUpload.STATUS_EXPIRED, updated_at=now)
    pending = receipts.filter(
        Q(status__in=ACTIVE)
        | Q(status__in=(*ENDED, ResumableUpload.STATUS_COMPLETED)) & ~Q(receipt_path='')
    ).order_by('updated_at').values_list('pk', flat=True)[:limit]
    results = {}
    for upload_id in pending:
        try:
            outcome = pump(upload_id)
        except Exception:
            logger.exception('Split upload sweep failed upload=%s', upload_id)
            outcome = 'error'
        results[outcome] = results.get(outcome, 0) + 1
    results['orphans'] = delete_orphans()
    return results


@shared_task
def check_part_invariants_task():
    from files.parts.monitors import run_checks
    return run_checks(alert=True)
