"""Narrow owner retry controls using fenced domain transitions + durable outbox.

No view impersonation, broker I/O, Telegram send or arbitrary process control.
"""
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
import os
import uuid
from django.conf import settings
from django.db import transaction
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from core.features import enabled
from core.models import ResourceLease, ResumableUpload, StoredFilePart, UploadAttempt, UploadJob
from core.upload_execution import transition_job, create_attempt_and_outbox
from core.staging import FilesystemStagingBackend, StagingError
from files.parts import config as part_config, pipeline
from .models import CommandReceipt


class CommandConflict(ValueError):
    pass


def retry_blocker(job):
    if not enabled('upload_retry'):
        return 'Upload retry is disabled.'
    if job.status != 'failed' or job.phase != 'failed' or job.stored_file_id:
        return 'Only failed, unfinished uploads are eligible.'
    if job.reason_code in {'provider_outcome_unknown', 'worker_lease_expired'}:
        return 'The provider outcome requires review.'
    attempt = job.current_attempt
    if not attempt or attempt.upload_job_id != job.pk or attempt.outcome != UploadAttempt.OUTCOME_CONFIRMED_FAILURE:
        return 'A confirmed failure is required before resending.'
    if job.attempts.filter(outcome__in=['unknown', 'pending']).exists():
        return 'An unresolved attempt requires review.'
    if ResourceLease.objects.filter(upload_attempt__upload_job=job, state__in=['active', 'quarantined']).exists():
        return 'Existing transfer leases require resolution.'
    if attempt.retry_after_at and attempt.retry_after_at > timezone.now():
        return 'The provider retry delay has not elapsed.'
    if job.staged_object_id and (job.staged_object.backend_kind != 'filesystem' or job.staged_object.state != 'ready'):
        return 'This control currently supports ready local staging only.'
    try:
        root = Path(settings.UPLOAD_STAGING_DIR).resolve()
        path = Path(job.staged_path).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size != job.size_bytes:
            return 'The local staged file is missing or does not match its recorded size.'
        if job.staged_object_id:
            staged = FilesystemStagingBackend().stat(job.staged_object.object_key)
            if staged.path.resolve() != path or staged.size_bytes != job.size_bytes:
                return 'The staged object reference does not match the local source.'
    except (OSError, ValueError, StagingError):
        return 'The local staged file cannot be verified.'
    return None


def preview_retry(actor, *, job_id, expected_version, reason):
    if not actor.is_active or not actor.is_superuser:
        raise PermissionDenied('Owner access required.')
    job = UploadJob.objects.select_related('current_attempt', 'staged_object').get(pk=job_id)
    if job.state_version != expected_version:
        raise CommandConflict('Upload changed. Refresh and preview again.')
    blocker = retry_blocker(job)
    if blocker:
        raise CommandConflict(blocker)
    return CommandReceipt.objects.create(actor=actor, job=job, expected_version=expected_version, reason=reason)


def _check_execution(actor, idempotency_key):
    if not actor.is_active or not actor.is_superuser:
        raise PermissionDenied('Owner access required.')
    try:
        uuid.UUID(idempotency_key)
    except (ValueError, TypeError, AttributeError):
        raise CommandConflict('A UUID idempotency key is required.')


def _lock_receipt(actor, receipt_id, idempotency_key, **target):
    """Lock this owner's receipt; one already accepted under the same key is a replay."""
    receipt = CommandReceipt.objects.select_for_update().get(pk=receipt_id, actor=actor, **target)
    if receipt.status == 'accepted':
        if receipt.idempotency_key == idempotency_key:
            return receipt
        raise CommandConflict('This preview has already been executed.')
    if receipt.status != 'previewed' or receipt.created_at < timezone.now() - timedelta(minutes=5):
        raise CommandConflict('Preview expired or invalid. Preview again.')
    if CommandReceipt.objects.filter(actor=actor, idempotency_key=idempotency_key).exclude(pk=receipt.pk).exists():
        raise CommandConflict('Idempotency key was used for a different command.')
    return receipt


def _accept(receipt, idempotency_key, result):
    receipt.status = 'accepted'
    receipt.idempotency_key = idempotency_key
    receipt.executed_at = timezone.now()
    receipt.result = result
    receipt.save(update_fields=['status', 'idempotency_key', 'executed_at', 'result'])


def execute_retry(actor, *, receipt_id, idempotency_key):
    _check_execution(actor, idempotency_key)
    with transaction.atomic():
        receipt = _lock_receipt(actor, receipt_id, idempotency_key, job__isnull=False)
        if receipt.status == 'accepted':
            return receipt
        job = UploadJob.objects.select_for_update(of=("self",)).select_related('current_attempt', 'staged_object').get(pk=receipt.job_id)
        if job.state_version != receipt.expected_version:
            raise CommandConflict('Upload changed. Refresh and preview again.')
        blocker = retry_blocker(job)
        if blocker:
            raise CommandConflict(blocker)
        # The domain's version CAS fences concurrent owner requests even on
        # databases where select_for_update is limited. Worker sends remain out
        # of this HTTP transaction; Beat publishes the durable intent later.
        job = transition_job(job.pk, expected_version=receipt.expected_version,
            phase=UploadJob.PHASE_RETRY_WAIT, status=UploadJob.STATUS_PENDING,
            next_eligible_at=timezone.now(), error_message='', actor_type='superadmin',
            actor_identifier=str(actor.pk), event_code='owner_retry_requested')
        job.task_id = str(uuid.uuid4())
        job.save(update_fields=['task_id'])
        attempt, outbox = create_attempt_and_outbox(job.pk)
        job.refresh_from_db()
        _accept(receipt, idempotency_key, {'job_id': job.pk, 'state_version': job.state_version,
            'attempt_id': str(attempt.pk), 'outbox_id': str(outbox.pk), 'dispatch': 'queued'})
        return receipt


# --- One parked part of a split upload (Stage 2) ---------------------------

PART_REASON_CODES = {'telegram_flood_wait', 'telegram_send_failed', 'telegram_outcome_unknown', 'telegram_size_mismatch'}


def part_reason_code(part):
    """A known code only: anything else recorded on the part stays on the server."""
    return part.last_error if part.last_error in PART_REASON_CODES else 'transfer_failed'


def part_version(part):
    """The part's state version. Every pipeline transition moves updated_at (microseconds)."""
    return (part.updated_at - datetime(1970, 1, 1, tzinfo=dt_timezone.utc)) // timedelta(microseconds=1)


def parked_parts():
    return StoredFilePart.objects.filter(
        state=StoredFilePart.STATE_STAGED, attempts__gte=part_config.max_attempts(),
        upload__status__in=pipeline.ACTIVE, upload__chunk_mode=ResumableUpload.MODE_SPLIT).select_related('upload')


def part_retry_blocker(part):
    if not enabled('upload_retry'):
        return 'Upload retry is disabled.'
    upload, now = part.upload, timezone.now()
    if upload is None or upload.status not in pipeline.ACTIVE:
        return 'This upload has already ended.'
    if upload.status == ResumableUpload.STATUS_RECEIVING and upload.expires_at <= now:
        return 'This upload has expired.'
    if part.state != StoredFilePart.STATE_STAGED or part.attempts < part_config.max_attempts():
        return 'This part is no longer waiting for an owner retry.'
    if part.next_eligible_at and part.next_eligible_at > now:
        return 'The provider retry delay has not elapsed.'
    try:
        if part.staging_deleted or os.path.getsize(pipeline.part_path(upload, part.index)) != part.size:
            return 'The local staged part is missing or does not match its recorded size.'
    except OSError:
        return 'The local staged part is missing or does not match its recorded size.'
    return None


def preview_part_retry(actor, *, part_id, expected_version, reason):
    if not actor.is_active or not actor.is_superuser:
        raise PermissionDenied('Owner access required.')
    part = StoredFilePart.objects.select_related('upload').get(pk=part_id)
    blocker = part_retry_blocker(part)
    if blocker:
        raise CommandConflict(blocker)
    if part_version(part) != expected_version:
        raise CommandConflict('Part changed. Refresh and preview again.')
    return CommandReceipt.objects.create(actor=actor, part=part, expected_version=expected_version, reason=reason)


def execute_part_retry(actor, *, receipt_id, idempotency_key):
    _check_execution(actor, idempotency_key)
    with transaction.atomic():
        receipt = _lock_receipt(actor, receipt_id, idempotency_key, part__isnull=False)
        if receipt.status == 'accepted':
            return receipt
        # Part before upload, the order finalize uses. The upload lock keeps a
        # cancellation from slipping in between this check and the commit.
        part = StoredFilePart.objects.select_for_update().get(pk=receipt.part_id)
        part.upload = ResumableUpload.objects.select_for_update().filter(pk=part.upload_id).first()
        blocker = part_retry_blocker(part)
        if blocker:
            raise CommandConflict(blocker)
        if part_version(part) != receipt.expected_version:
            raise CommandConflict('Part changed. Refresh and preview again.')
        _accept(receipt, idempotency_key, {'part_id': part.pk, 'upload_id': str(part.upload_id),
            'part_number': part.index + 1, 'part_count': pipeline.upload_part_count(part.upload), 'dispatch': 'queued'})
        # The compare-and-swap fences concurrent owners and workers even where
        # select_for_update does nothing; losing it rolls the receipt back. The
        # pump is enqueued by transaction.on_commit.
        if not pipeline.retry_parked_part(part.pk, expected_updated_at=part.updated_at):
            raise CommandConflict('Part changed. Refresh and preview again.')
        return receipt
