import os
import logging
from celery import shared_task
from .models import StoredFile, UploadJob, ResumableUpload
from .staging import StagingCapacityError, StagingConfigurationError, StagingUnavailableError, verify_staging_location
from .upload_execution import StaleUploadState
from .telegram_utils import (
    upload_file_via_owned_session_async,
    upload_file_via_user_client_async,
    upload_file_with_bot_pool,
    TelegramSendOutcomeUnknown,
)
import asyncio
import uuid
import threading
from time import monotonic
from functools import wraps
from django.utils import timezone
from django.conf import settings
from django.db import connections, transaction
from django.db.models import F


logger = logging.getLogger(__name__)


def start_attempt_heartbeat(attempt_id, worker_id):
    """Keep durable ownership alive during blocking Telegram I/O."""
    from core.upload_execution import heartbeat_worker, renew_attempt_leases

    stopped = threading.Event()

    def run():
        interval = max(1, settings.UPLOAD_HEARTBEAT_SECONDS)
        try:
            while not stopped.wait(interval):
                try:
                    renew_attempt_leases(attempt_id)
                    heartbeat_worker(worker_id)
                except Exception:
                    logger.exception('Upload heartbeat failed attempt_id=%s', attempt_id)
        finally:
            connections.close_all()

    thread = threading.Thread(target=run, name=f'upload-heartbeat-{attempt_id}', daemon=True)
    thread.start()
    return stopped, thread


@shared_task
def publish_pending_upload_outbox(limit=50):
    """Publish due durable upload intents; failures remain queued for later retry."""
    from core.models import DispatchOutbox
    from core.upload_execution import publish_outbox_entry

    now = timezone.now()
    from core.upload_execution import select_fair_outbox_ids
    entries = list(DispatchOutbox.objects.filter(
        pk__in=select_fair_outbox_ids(limit=limit, now=now),
    ))
    published = delayed = 0
    for entry in entries:
        try:
            if publish_outbox_entry(entry.pk):
                published += 1
        except Exception:
            delayed += 1
            logger.exception('Outbox publication delayed outbox_id=%s', entry.pk)
    return {'published': published, 'delayed': delayed}


@shared_task
def reconcile_expired_upload_leases():
    """Fence expired resource ownership and place in-flight sends into reconciliation."""
    from core.upload_execution import release_expired_leases
    return {'expired_leases': release_expired_leases()}


@shared_task
def mark_stale_upload_workers():
    from core.upload_execution import mark_stale_workers_offline
    return {'offline_workers': mark_stale_workers_offline()}


@shared_task
def reconcile_unknown_upload_outcomes(limit=50):
    """Resolve exact correlation markers before escalating uncertain sends to review."""
    from core.models import UploadAttempt
    from core.telegram_utils import TelegramSessionAuthorizationError, find_message_by_operation_token
    from core.upload_execution import confirm_reconciled_attempt, reconcile_unknown_attempts

    resolved = 0
    attempts = UploadAttempt.objects.select_related('channel').filter(
        outcome=UploadAttempt.OUTCOME_UNKNOWN,
        upload_job__phase=UploadJob.PHASE_RECONCILING,
        upload_job__current_attempt_id=F('pk'),
        channel__isnull=False,
    ).order_by('finished_at')[:limit]
    deadline = monotonic() + 12
    for attempt in attempts:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        try:
            receipt = find_message_by_operation_token(
                attempt.channel.chat_id, str(attempt.operation_id), timeout=remaining,
            )
            if receipt:
                confirm_reconciled_attempt(attempt.pk, receipt)
                resolved += 1
        except StaleUploadState:
            continue
        except (TimeoutError, TelegramSessionAuthorizationError):
            logger.info('Upload reconciliation deferred because the Telegram session is unavailable.')
            break
        except Exception:
            logger.exception('Upload reconciliation lookup failed attempt_id=%s', attempt.pk)
    return {'resolved': resolved, 'review_required': reconcile_unknown_attempts(limit=limit)}


@shared_task
def schedule_due_upload_retries(limit=50):
    """Turn eligible confirmed failures into new attempts without sleeping workers."""
    from core.models import UploadJob
    from core.upload_execution import InvalidUploadTransition, create_attempt_and_outbox

    now = timezone.now()
    scheduled = 0
    jobs = UploadJob.objects.filter(
        phase=UploadJob.PHASE_RETRY_WAIT,
        next_eligible_at__lte=now,
        stored_file__isnull=True,
    ).order_by('next_eligible_at')[:limit]
    for job in jobs:
        try:
            create_attempt_and_outbox(job.pk)
            scheduled += 1
        except InvalidUploadTransition:
            continue
    return {'scheduled': scheduled}


@shared_task
def cleanup_completed_upload_staging(limit=50):
    """Delete only sources whose provider result and database completion are durable."""
    from core.models import StagedObject, UploadJob
    from core.staging import StagingError, StagingNotFoundError, get_staging_backend

    backend = get_staging_backend()
    cleaned = delayed = 0
    sources = StagedObject.objects.select_related('upload_job').filter(
        state=StagedObject.STATE_CLEANUP_PENDING,
        backend_kind=settings.UPLOAD_STAGING_BACKEND,
        storage_domain=settings.UPLOAD_STAGING_DOMAIN,
        upload_job__status=UploadJob.STATUS_SUCCESS,
        upload_job__stored_file__isnull=False,
    ).order_by('cleanup_requested_at')[:limit]
    for source in sources:
        try:
            backend.delete(source.object_key)
        except StagingNotFoundError:
            pass  # The previous cleanup may have removed the object before its database commit.
        except StagingError as exc:
            delayed += 1
            source.cleanup_evidence = {**source.cleanup_evidence, 'last_error': str(exc)}
            source.save(update_fields=['cleanup_evidence', 'updated_at'])
            logger.warning('Staging cleanup delayed object=%s: %s', source.pk, exc)
            continue
        source.state = StagedObject.STATE_DELETED
        source.deleted_at = timezone.now()
        source.cleanup_evidence = {**source.cleanup_evidence, 'deleted_after_completed_upload': True}
        source.save(update_fields=['state', 'deleted_at', 'cleanup_evidence', 'updated_at'])
        cleaned += 1
    return {'cleaned': cleaned, 'delayed': delayed}


@shared_task
def cleanup_abandoned_staging(limit=100):
    """Remove staged copies whose request died before a job referenced them (F-3).

    Only copies that still carry their write marker are considered, so a file
    this code did not write, or one accepted earlier, is never deleted just
    because the database (for example a restored backup) does not know it.
    """
    from core.models import StagedObject, UploadJob
    from core.staging import get_staging_backend

    backend = get_staging_backend()
    removed = settled = 0
    for key in backend.abandoned(settings.UPLOAD_STAGING_ABANDONED_SECONDS)[:limit]:
        if (StagedObject.objects.filter(object_key=key).exists()
                or UploadJob.objects.filter(staged_path__endswith=key).exists()):
            backend.settle(key)  # The job was recorded; only the marker was left behind.
            settled += 1
        else:
            backend.discard(key)
            removed += 1
    return {'removed': removed, 'settled': settled}


def remove_resumable_receipt_bytes(receipt_path):
    try:
        os.unlink(receipt_path)
    except FileNotFoundError:
        return True
    except OSError:
        logger.warning('Resumable upload receipt could not be removed; cleanup will retry.')
        return False
    return True


@shared_task
def cleanup_expired_resumable_uploads(limit=100):
    """Remove abandoned partial bytes and leftover bytes from completed receipts."""
    from django.db.models import Q

    now = timezone.now()
    expired = removed = 0
    receipts = ResumableUpload.objects.filter(
        Q(status__in=[ResumableUpload.STATUS_RECEIVING, ResumableUpload.STATUS_FINALIZING,
                      ResumableUpload.STATUS_EXPIRED], expires_at__lte=now, upload_job__isnull=True)
        | Q(status=ResumableUpload.STATUS_COMPLETED, upload_job__isnull=False),
    ).exclude(receipt_path='').exclude(
        # Split receipts (Stage 2) hold a directory of parts and may still be
        # storing them after the client left; files.tasks.sweep_split_uploads owns them.
        chunk_mode=ResumableUpload.MODE_SPLIT,
    ).order_by('expires_at')
    for pk in list(receipts.values_list('pk', flat=True)[:limit]):
        with transaction.atomic():
            receipt = receipts.select_for_update().filter(pk=pk).first()
            if receipt is None:
                continue
            if not receipt.upload_job_id and receipt.status != ResumableUpload.STATUS_EXPIRED:
                receipt.status = ResumableUpload.STATUS_EXPIRED
                receipt.save(update_fields=['status', 'updated_at'])
                expired += 1
            existed = os.path.isfile(receipt.receipt_path)
            if not remove_resumable_receipt_bytes(receipt.receipt_path):
                continue
            if existed:
                removed += 1
            receipt.receipt_path = ''
            receipt.save(update_fields=['receipt_path', 'updated_at'])
    return {'expired': expired, 'removed': removed}


@shared_task
def deliver_pending_operational_alerts(limit=50):
    from core.alerts import deliver_operational_alert
    from core.models import OperationalAlert

    delivered = failed = 0
    alerts = OperationalAlert.objects.filter(
        resolved_at__isnull=True, delivered_at__isnull=True).order_by('last_seen_at')[:limit]
    for alert in alerts:
        if deliver_operational_alert(alert):
            delivered += 1
        else:
            failed += 1
    return {'delivered': delivered, 'failed': failed}


@shared_task
def check_invariants_task():
    """Run every Invariant Ledger monitor; violations become deduplicated alerts."""
    from core.invariant_monitors import run_monitors
    results = run_monitors()
    failing = {result.name: result.error or result.violations for result in results if result.error or result.violations}
    return {'monitors': len(results), 'failing': failing}


@shared_task
def run_replica_backup(run_id):
    from core.recovery import execute_run
    execute_run(run_id)


@shared_task
def schedule_replica_backup():
    from core.features import enabled
    from core.models import BackupRun
    if not enabled('backup_jobs'):
        return {'status': 'disabled'}
    if BackupRun.objects.filter(status__in=['pending', 'processing']).exists():
        return {'status': 'busy'}
    run = BackupRun.objects.create()
    # Execute in the current worker so dispatch failure cannot orphan a scheduled run.
    from core.recovery import execute_run
    execute_run(run.pk)
    return {'run_id': str(run.pk)}


def build_upload_success_payload(stored_file):
    return {
        "status": "success",
        "file_id": stored_file.file_id,
        "filename": stored_file.original_filename,
    }


def record_pre_send_failure(claim, error, *, during_telegram_preparation=False):
    from core.upload_execution import mark_attempt_confirmed_failure

    if during_telegram_preparation:
        temporary = isinstance(error, (ConnectionError, TimeoutError))
        return mark_attempt_confirmed_failure(
            claim,
            reason_code='telegram_preparation_unavailable' if temporary else 'telegram_preparation_failed',
            message='The file could not be prepared for posting to Telegram.', retry_eligible=temporary,
        )
    if isinstance(error, StagingCapacityError):
        return mark_attempt_confirmed_failure(
            claim, reason_code='staging_capacity_unavailable',
            message='The worker needs more available disk space before transfer.', retry_eligible=True,
        )
    if isinstance(error, StagingUnavailableError):
        return mark_attempt_confirmed_failure(
            claim, reason_code='staging_provider_unavailable',
            message='The staging service could not be reached before transfer.',
        )
    if isinstance(error, StagingConfigurationError):
        return mark_attempt_confirmed_failure(
            claim, reason_code='staging_configuration_mismatch',
            message='The worker staging configuration needs attention.', retry_eligible=False,
        )
    return mark_attempt_confirmed_failure(
        claim, reason_code='staging_verification_failed',
        message='Staged upload content could not be verified.', retry_eligible=False,
    )


def dispatch_upload_job(upload_job, *, task_id=None):
    """
    Route an UploadJob to the correct Celery task without changing the public
    upload_large_file_task entry point.
    """
    task_id = task_id or upload_job.task_id or str(uuid.uuid4())
    if not UploadJob.objects.filter(pk=upload_job.pk, status=UploadJob.STATUS_PENDING).update(task_id=task_id):
        raise ValueError('Only pending jobs can be dispatched')
    upload_job.task_id = task_id
    if upload_job.size_bytes > settings.BOT_UPLOAD_MAX_SIZE:
        logger.info("Dispatching upload job id=%s to large-file task", upload_job.id)
        return upload_large_file_task.apply_async(
            args=[upload_job.id], task_id=task_id,
            queue=getattr(settings, 'TELEGRAM_SESSION_QUEUE', 'telegram-session'),
        )
    logger.info("Dispatching upload job id=%s to bot task", upload_job.id)
    return upload_bot_file_task.apply_async(args=[upload_job.id], task_id=task_id)


def claimed_upload(task):
    @wraps(task)
    def run(self, upload_job_id):
        job = UploadJob.objects.select_related('current_attempt').filter(pk=upload_job_id).first()
        if not job or job.status != UploadJob.STATUS_PENDING:
            return {'status': 'ignored', 'upload_id': upload_job_id}
        if self.request.id and job.task_id != self.request.id:
            return {'status': 'ignored', 'upload_id': upload_job_id}
        claim = None
        if job.current_attempt_id:
            from core.upload_execution import (
                CapacityUnavailable,
                defer_attempt_for_capacity,
                claim_attempt,
                current_worker_registration,
            )
            try:
                claim = claim_attempt(job.pk, job.current_attempt_id, worker=current_worker_registration())
            except CapacityUnavailable:
                defer_attempt_for_capacity(job.pk, job.current_attempt_id)
                return {'status': 'deferred', 'upload_id': upload_job_id}
            except StaleUploadState:
                return {'status': 'ignored', 'upload_id': upload_job_id}
        elif not UploadJob.objects.filter(pk=upload_job_id, status=UploadJob.STATUS_PENDING).update(
            status=UploadJob.STATUS_PROCESSING, updated_at=timezone.now(),
        ):
            return {'status': 'ignored', 'upload_id': upload_job_id}
        return task(self, upload_job_id, claim)
    return run


@shared_task(bind=True)
@claimed_upload
def upload_bot_file_task(self, upload_job_id, claim=None):
    """Upload a staged small file to Telegram through the active bot pool."""
    upload_job = UploadJob.objects.select_related('user', 'api_key', 'channel').get(id=upload_job_id)
    file_path = upload_job.staged_path
    scratch_path = None
    heartbeat = None
    send_intent_recorded = False

    try:
        selected_bot = None
        logger.info("Bot upload task started job_id=%s task_id=%s", upload_job_id, self.request.id)
        if claim:
            from core.staging import get_staging_backend, materialize_for_transfer
            from core.upload_execution import record_send_intent
            from core.models import UploadAttempt
            attempt = UploadAttempt.objects.get(pk=claim.attempt_id)
            heartbeat = start_attempt_heartbeat(attempt.pk, attempt.worker_id)
            if upload_job.staged_object_id:
                verify_staging_location(upload_job.staged_object)
                file_path, is_scratch = materialize_for_transfer(
                    get_staging_backend(), upload_job.staged_object.object_key,
                    suffix=os.path.splitext(upload_job.original_filename)[1],
                    expected_size=upload_job.staged_object.actual_size_bytes,
                    expected_sha256=upload_job.staged_object.sha256,
                )
                scratch_path = file_path if is_scratch else None
            selected_bot = attempt.bot
            record_send_intent(claim)
            send_intent_recorded = True
        try:
            file_id, message_id, bot = upload_file_with_bot_pool(
                file_path,
                upload_job.mime_type,
                upload_job.channel.chat_id,
                bot=selected_bot,
                operation_token=str(attempt.operation_id) if upload_job.current_attempt_id else None,
            )
        except TelegramSendOutcomeUnknown:
            raise
        except Exception:
            # A tracked attempt has recorded send intent. Switching transport after
            # that point could create a second Telegram copy when the bot outcome is
            # merely unknown. Legacy jobs retain their historical fallback contract.
            if upload_job.current_attempt_id:
                raise
            logger.warning(
                "Bot pool unavailable; using legacy user-client fallback job_id=%s",
                upload_job_id,
                exc_info=True,
            )
            file_id, message_id = asyncio.run(upload_file_via_user_client_async(
                file_path,
                upload_job.mime_type,
                upload_job.channel.chat_id,
                operation_token=str(attempt.operation_id) if upload_job.current_attempt_id else None,
            ))
            bot = None
        logger.info("Bot upload to Telegram completed job_id=%s file_id=%s message_id=%s", upload_job_id, file_id, message_id)
        if bot is not None:
            from core.upload_execution import record_bot_channel_result
            record_bot_channel_result(bot.pk, upload_job.channel_id, success=True)

        if claim:
            from core.upload_execution import finalize_attempt_success
            upload_job = finalize_attempt_success(
                claim, bot=bot,
                provider_receipt={'file_id': str(file_id), 'message_id': int(message_id), 'transport': 'bot'},
            )
            stored_file = upload_job.stored_file
        else:
            stored_file, _created = StoredFile.objects.get_or_create(
                file_id=str(file_id),
                defaults={
                    "message_id": int(message_id),
                    "original_filename": upload_job.original_filename,
                    "mime_type": upload_job.mime_type,
                    "size_bytes": upload_job.size_bytes,
                    "uploader": upload_job.user,
                    "api_key": upload_job.api_key,
                    "bot": bot,
                    "channel": upload_job.channel,
                    "is_large_file": False,
                },
            )
            if (stored_file.uploader_id != upload_job.user_id or
                    stored_file.channel_id != upload_job.channel_id or
                    stored_file.message_id != int(message_id)):
                raise ValueError('Provider file identity conflicts with an existing record')
            upload_job.status = UploadJob.STATUS_SUCCESS
            upload_job.stored_file = stored_file
            upload_job.error_message = ''
            upload_job.save(update_fields=['status', 'stored_file', 'error_message', 'updated_at'])
        logger.info("Bot upload task succeeded job_id=%s stored_file_id=%s", upload_job_id, stored_file.id)

        return build_upload_success_payload(stored_file)

    except StaleUploadState:
        return {'status': 'ignored', 'upload_id': upload_job_id}
    except Exception as e:
        from core.alerts import record_operational_alert
        record_operational_alert(
            'upload.bot.failed', severity='critical', dedupe_key=f'upload:{upload_job_id}:bot',
            detail={'upload_job_id': upload_job_id, 'error': str(e)[:500]},
        )
        if 'selected_bot' in locals() and selected_bot is not None:
            from core.upload_execution import record_bot_channel_result
            message = str(e).lower()
            category = 'permission_denied' if any(term in message for term in ('forbidden', 'not a member', 'chat not found', 'admin')) else 'telegram_error'
            record_bot_channel_result(selected_bot.pk, upload_job.channel_id, success=False, category=category)
        if claim and send_intent_recorded:
            from core.upload_execution import mark_attempt_unknown
            try:
                mark_attempt_unknown(claim, 'provider_outcome_unknown')
            except Exception:
                logger.exception("Unable to record uncertain bot outcome job_id=%s", upload_job_id)
        elif claim:
            try:
                record_pre_send_failure(claim, e)
            except Exception:
                logger.exception("Unable to record pre-send bot failure job_id=%s", upload_job_id)
        else:
            upload_job.status = UploadJob.STATUS_FAILED
            upload_job.error_message = 'Storage upload failed; staged content retained for retry.'
            upload_job.save(update_fields=['status', 'error_message', 'updated_at'])
        logger.exception("Bot upload task failed job_id=%s", upload_job_id)
        raise e
    finally:
        if heartbeat:
            heartbeat[0].set()
            heartbeat[1].join(timeout=1)
        if scratch_path and os.path.exists(scratch_path):
            os.unlink(scratch_path)
        # New staged-object records are cleaned independently after the transaction
        # that records Telegram receipt and StoredFile success. Legacy jobs keep the
        # previous cleanup behavior until they are migrated into that register.
        if not upload_job.staged_object_id and upload_job.status == UploadJob.STATUS_SUCCESS and os.path.exists(file_path):
            os.unlink(file_path)
            logger.info("Deleted staged upload file job_id=%s path=%s", upload_job_id, file_path)

@shared_task(bind=True)
@claimed_upload
def upload_large_file_task(self, upload_job_id, claim=None):
    """
    Celery task to upload a large file to Telegram.
    """
    upload_job = UploadJob.objects.select_related('user', 'api_key', 'channel').get(id=upload_job_id)
    file_path = upload_job.staged_path
    scratch_path = None
    heartbeat = None
    send_intent_recorded = False
    telegram_preparation_started = False

    def commit_send_intent():
        nonlocal send_intent_recorded
        from core.upload_execution import record_send_intent

        try:
            record_send_intent(claim)
            send_intent_recorded = True
        finally:
            connections.close_all()

    async def before_publish():
        await asyncio.to_thread(commit_send_intent)

    try:
        logger.info("Large upload task started job_id=%s task_id=%s", upload_job_id, self.request.id)
        if claim:
            from core.staging import get_staging_backend, materialize_for_transfer
            from core.models import UploadAttempt
            attempt = UploadAttempt.objects.get(pk=claim.attempt_id)
            heartbeat = start_attempt_heartbeat(attempt.pk, attempt.worker_id)
            if upload_job.staged_object_id:
                verify_staging_location(upload_job.staged_object)
                file_path, is_scratch = materialize_for_transfer(
                    get_staging_backend(), upload_job.staged_object.object_key,
                    suffix=os.path.splitext(upload_job.original_filename)[1],
                    expected_size=upload_job.staged_object.actual_size_bytes,
                    expected_sha256=upload_job.staged_object.sha256,
                )
                scratch_path = file_path if is_scratch else None
        telegram_preparation_started = True
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            file_id, message_id = loop.run_until_complete(
                upload_file_via_owned_session_async(
                    file_path,
                    upload_job.original_filename,
                    upload_job.channel.chat_id,
                    operation_token=str(attempt.operation_id) if claim else None,
                    before_publish=before_publish if claim else None,
                )
            )
            logger.info("Large upload to Telegram completed job_id=%s file_id=%s message_id=%s", upload_job_id, file_id, message_id)
        finally:
            loop.close()

        if claim:
            from core.upload_execution import finalize_attempt_success
            upload_job = finalize_attempt_success(
                claim,
                provider_receipt={'file_id': str(file_id), 'message_id': int(message_id), 'transport': 'user_client'},
            )
            stored_file = upload_job.stored_file
        else:
            stored_file = StoredFile.objects.create(
                file_id=str(file_id),
                message_id=int(message_id),
                original_filename=upload_job.original_filename,
                mime_type=upload_job.mime_type,
                size_bytes=upload_job.size_bytes,
                uploader=upload_job.user,
                api_key=upload_job.api_key,
                channel=upload_job.channel,
                is_large_file=True,
            )
            upload_job.status = UploadJob.STATUS_SUCCESS
            upload_job.stored_file = stored_file
            upload_job.error_message = ''
            upload_job.save(update_fields=['status', 'stored_file', 'error_message', 'updated_at'])
        logger.info("Large upload task succeeded job_id=%s stored_file_id=%s", upload_job_id, stored_file.id)

        return build_upload_success_payload(stored_file)

    except StaleUploadState:
        return {'status': 'ignored', 'upload_id': upload_job_id}
    except Exception as e:
        from core.alerts import record_operational_alert
        record_operational_alert(
            'upload.user_session.failed', severity='critical', dedupe_key=f'upload:{upload_job_id}:session',
            detail={'upload_job_id': upload_job_id, 'error': str(e)[:500]},
        )
        if claim and send_intent_recorded:
            from core.upload_execution import mark_attempt_unknown
            try:
                mark_attempt_unknown(claim, 'provider_outcome_unknown')
            except Exception:
                logger.exception("Unable to record uncertain large upload outcome job_id=%s", upload_job_id)
        elif claim:
            try:
                record_pre_send_failure(claim, e, during_telegram_preparation=telegram_preparation_started)
            except Exception:
                logger.exception("Unable to record pre-send large failure job_id=%s", upload_job_id)
        else:
            upload_job.status = UploadJob.STATUS_FAILED
            upload_job.error_message = 'Storage upload failed; staged content retained for retry.'
            upload_job.save(update_fields=['status', 'error_message', 'updated_at'])
        logger.exception("Large upload task failed job_id=%s", upload_job_id)
        raise e
    finally:
        if heartbeat:
            heartbeat[0].set()
            heartbeat[1].join(timeout=1)
        if scratch_path and os.path.exists(scratch_path):
            os.unlink(scratch_path)
        if not upload_job.staged_object_id and upload_job.status == UploadJob.STATUS_SUCCESS and os.path.exists(file_path):
            os.unlink(file_path)
            logger.info("Deleted staged upload file job_id=%s path=%s", upload_job_id, file_path)
