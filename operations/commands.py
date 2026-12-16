"""Narrow owner retry control using fenced domain transitions + durable outbox.

No view impersonation, broker I/O, Telegram send or arbitrary process control.
"""
from datetime import timedelta
from pathlib import Path
import uuid
from django.conf import settings
from django.db import transaction
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from core.features import enabled
from core.models import UploadJob, UploadAttempt, ResourceLease
from core.upload_execution import transition_job, create_attempt_and_outbox
from core.staging import FilesystemStagingBackend, StagingError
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


def execute_retry(actor, *, receipt_id, idempotency_key):
    if not actor.is_active or not actor.is_superuser:
        raise PermissionDenied('Owner access required.')
    try:
        uuid.UUID(idempotency_key)
    except (ValueError, TypeError, AttributeError):
        raise CommandConflict('A UUID idempotency key is required.')
    with transaction.atomic():
        receipt = CommandReceipt.objects.select_for_update().get(pk=receipt_id, actor=actor)
        if receipt.status == 'accepted':
            if receipt.idempotency_key == idempotency_key:
                return receipt
            raise CommandConflict('This preview has already been executed.')
        if receipt.status != 'previewed' or receipt.created_at < timezone.now() - timedelta(minutes=5):
            raise CommandConflict('Preview expired or invalid. Preview again.')
        if CommandReceipt.objects.filter(actor=actor, idempotency_key=idempotency_key).exclude(pk=receipt.pk).exists():
            raise CommandConflict('Idempotency key was used for a different command.')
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
        receipt.status = 'accepted'
        receipt.idempotency_key = idempotency_key
        receipt.executed_at = timezone.now()
        receipt.result = {'job_id': job.pk, 'state_version': job.state_version,
            'attempt_id': str(attempt.pk), 'outbox_id': str(outbox.pk), 'dispatch': 'queued'}
        receipt.save(update_fields=['status', 'idempotency_key', 'executed_at', 'result'])
        return receipt
