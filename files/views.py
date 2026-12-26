import os
from hashlib import sha256
import re
import mimetypes
import shutil
import tempfile
import uuid
import json
import logging
from types import SimpleNamespace
from functools import wraps
from django.utils.http import content_disposition_header
from urllib.parse import urlencode
from django.shortcuts import get_object_or_404
from django.http import JsonResponse, HttpResponse, FileResponse, HttpResponseServerError, HttpResponseNotFound, StreamingHttpResponse
from django.contrib.auth.decorators import login_required
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from django.db.models import Count, F, Sum
from django.db.models.functions import Coalesce
from django.conf import settings
from django.core import signing
from django.core.files import File
from django.middleware.csrf import CsrfViewMiddleware
from core.models import StoredFile, User, APIKey, DiningRoomMember, Bot, DiningRoom, UploadJob, ResumableUpload, StagedObject, SchedulingAccount
from core.tasks import dispatch_upload_job, remove_resumable_receipt_bytes
from core.staging import (
    DEFAULT_CHUNK_SIZE, StagingCapacityError, StagingNotFoundError, StagingError, StagingIntegrityError,
    ensure_disk_capacity, get_staging_backend, raise_if_disk_full, upload_file_limit, verify_staging_location,
)
from core.upload_execution import create_attempt_and_outbox, publish_outbox_entry
from celery.result import AsyncResult
from core.telegram_utils import (
    upload_file_to_telegram,
    failure_kind,
    get_file_from_telegram,
    telegram_get,
    stream_file_via_user_client,
    add_bots_to_channel,
    upload_file_via_user_client,
    ensure_bot_in_channel,
    upload_file_with_bot_pool,
    forward_message_via_user_client,
    ChatNotFoundError, TelegramSendOutcomeUnknown,
    delete_message_via_user_client,
    delete_message_via_bot,
)
import requests  # noqa: F401  (tests replace files.views.requests.get)
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.timezone import now
from datetime import timedelta
from django.db import transaction, IntegrityError
from telethon.sync import TelegramClient
from django.http import JsonResponse, HttpResponse, HttpResponseNotFound, HttpResponseServerError
from .downloads import UnsatisfiableRange, parse_byte_range
from . import parallel_chunks
from . import dedup as upload_dedup
from .upload_slots import chunk_slots
from core.crashpoints import crashpoint, register as register_crashpoints

# Fault-injection points (Evaluation Philosophy L5); no-ops unless a test arms them.
register_crashpoints(
    'staging_written_before_job',
    'sequential_chunk_appended_before_commit',
    'chunk_reserved_before_write', 'chunk_written_before_commit', 'chunk_committed_before_response',
    'finalize_marked_before_staging', 'finalize_staged_before_link', 'finalize_linked_before_cleanup',
)


logger = logging.getLogger(__name__)
UPLOAD_STORAGE_FULL_MESSAGE = 'Temporary upload storage is full. Retry later.'


def safe_file_response(view):
    """Keep stored content outside the application's script execution boundary."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        response['Cache-Control'] = 'private, no-store'
        response['X-Content-Type-Options'] = 'nosniff'
        response['Content-Security-Policy'] = "sandbox; default-src 'none'; base-uri 'none'; form-action 'none'"
        content_type = response.get('Content-Type', '').split(';')[0]
        safe_inline = {'image/jpeg', 'image/png', 'image/gif', 'image/webp', 'text/plain'}
        if response.status_code in {200, 206} and content_type not in safe_inline:
            disposition = response.get('Content-Disposition', 'attachment')
            response['Content-Disposition'] = disposition.replace('inline', 'attachment', 1)
        return response
    return wrapped


STUCK_REASON_NOT_DISPATCHED = "not_dispatched"
STUCK_REASON_DISPATCH_FAILED = "dispatch_failed"
STUCK_REASON_PENDING_TIMEOUT = "pending_timeout"
STUCK_REASON_CELERY_STATUS_UNAVAILABLE = "celery_status_unavailable"
STUCK_REASON_STAGED_FILE_MISSING = "staged_file_missing"

def stream_response_and_close(requests_response, chunk_size=8192):
    """
    Generator that streams content from requests.Response and ensures
    the connection is closed when done (avoids connection pool exhaustion).
    """
    try:
        for chunk in requests_response.iter_content(chunk_size=chunk_size):
            if chunk:  # Filter out keep-alive chunks
                yield chunk
    finally:
        requests_response.close()


def mask_api_key(key: str | None) -> str | None:
    """Return an API key masked except for the last 4 characters."""
    if not key:
        return None
    suffix = key[-4:]
    return f"sk-{'*' * 12}{suffix}"


def mask_api_key_obj(api_key: APIKey | None) -> str | None:
    if not api_key:
        return None
    return api_key.masked_key()


def uses_user_client(stored_file: StoredFile) -> bool:
    """Treat bot-less records as user-client uploads for compatibility."""
    return stored_file.is_large_file or stored_file.bot is None


def build_storage_stream_response(stored_file, byte_range, as_attachment, bot_timeout):
    """Build a bounded streaming response for either Telegram transport."""
    if getattr(stored_file, 'part_count', 1) > 1:
        # Stage 2: several messages; one-part files keep the path below unchanged.
        from files.parts.reads import stream_range
        stream = stream_range(stored_file, byte_range.start, byte_range.end)
    elif uses_user_client(stored_file):
        stream_kwargs = {}
        if byte_range.partial:
            stream_kwargs = {'offset': byte_range.start, 'length': byte_range.length}
        stream = stream_file_via_user_client(
            stored_file.message_id,
            stored_file.channel.chat_id,
            stored_file.size_bytes,
            **stream_kwargs,
        )
    else:
        bot = stored_file.bot
        if bot is None:
            raise RuntimeError("Missing bot for bot-based file")
        file_url = get_file_from_telegram(stored_file.file_id, bot.token)
        request_kwargs = {'stream': True, 'timeout': bot_timeout}
        if byte_range.partial:
            request_kwargs['headers'] = {
                'Range': f'bytes={byte_range.start}-{byte_range.end}',
            }
        upstream = telegram_get(file_url, **request_kwargs)
        if not upstream.ok:
            upstream.close()
            raise RuntimeError('Storage provider unavailable')
        if byte_range.partial:
            content_range = upstream.headers.get('Content-Range', '')
            if upstream.status_code != 206 or content_range != byte_range.content_range:
                upstream.close()
                raise RuntimeError('Storage provider returned an invalid byte range')
        stream = stream_response_and_close(upstream)

    response = StreamingHttpResponse(
        stream,
        status=206 if byte_range.partial else 200,
        content_type=stored_file.mime_type,
    )
    response['Content-Disposition'] = content_disposition_header(
        as_attachment,
        stored_file.display_name or stored_file.original_filename,
    )
    response['Content-Length'] = str(byte_range.length)
    response['Accept-Ranges'] = 'bytes'
    if byte_range.partial:
        response['Content-Range'] = byte_range.content_range
    return response


def resolve_upload_method(stored_file: StoredFile) -> str:
    return "user_client" if uses_user_client(stored_file) else "bot"


FILE_SHARE_SIGNING_SALT = "telestore.file-share.v1"


def make_share_token(stored_file: StoredFile, mode: str) -> str:
    expires_at = stored_file.public_expires_at.isoformat() if stored_file.public_expires_at else None
    return signing.dumps(
        {
            "file_id": stored_file.file_id,
            "mode": mode,
            "expires_at": expires_at,
            "version": stored_file.share_version,
        },
        salt=FILE_SHARE_SIGNING_SALT,
    )


def signed_share_url(stored_file: StoredFile, request, mode: str) -> str | None:
    if not stored_file.is_public:
        return None

    base_url = stored_file.view_url(request) if mode == "view" else stored_file.download_url(request)
    if not stored_file.public_expires_at:
        return base_url

    token = make_share_token(stored_file, mode)
    return f"{base_url}?{urlencode({'token': token})}"


def has_signed_share_access(request, stored_file: StoredFile, mode: str) -> bool:
    token = request.GET.get("token")
    if not token or not stored_file.is_public:
        return False

    try:
        payload = signing.loads(token, salt=FILE_SHARE_SIGNING_SALT)
    except signing.BadSignature:
        return False

    if payload.get("file_id") != stored_file.file_id or payload.get("mode") != mode:
        return False
    if payload.get('version', 0) != stored_file.share_version:
        return False

    expires_at_value = payload.get("expires_at")
    if not expires_at_value:
        return stored_file.public_expires_at is None

    expires_at = parse_datetime(expires_at_value)
    if expires_at is None:
        return False
    if timezone.is_naive(expires_at):
        expires_at = timezone.make_aware(expires_at, timezone.get_current_timezone())
    return expires_at > timezone.now() and stored_file.public_expires_at == expires_at


def owner_can_access_file(request, stored_file: StoredFile, api_key: APIKey | None) -> bool:
    if api_key:
        return stored_file.uploader_id == api_key.user_id
    return request.user.is_authenticated and stored_file.uploader_id == request.user.id


def can_access_file(request, stored_file: StoredFile, mode: str, api_key: APIKey | None = None) -> bool:
    if getattr(stored_file, 'deleted_at', None):
        return False
    if owner_can_access_file(request, stored_file, api_key):
        return True
    from core.features import enabled
    if not enabled('public_sharing', context=request):
        return False
    if not stored_file.public_access_is_active():
        return False
    if stored_file.public_expires_at:
        return has_signed_share_access(request, stored_file, mode)
    return True


def build_share_payload(stored_file: StoredFile, request):
    return {
        "is_public": stored_file.is_public,
        "public_expires_at": stored_file.public_expires_at.isoformat() if stored_file.public_expires_at else None,
        "share_view_url": signed_share_url(stored_file, request, "view"),
        "share_download_url": signed_share_url(stored_file, request, "download"),
    }


def build_file_payload(stored_file: StoredFile, request):
    return {
        "file_id": stored_file.file_id,
        "view_url": stored_file.view_url(request),
        "download_url": stored_file.download_url(request),
        "upload_method": resolve_upload_method(stored_file),
        **build_share_payload(stored_file, request),
    }


def upsert_stored_file_record(*, file_id, message_id, uploaded_file, mime_type, file_size, user, api_key, bot, channel, is_large_file):
    file_id = str(file_id)
    defaults = {
        "message_id": message_id,
        "original_filename": uploaded_file.name,
        "mime_type": mime_type,
        "size_bytes": file_size,
        "uploader": user,
        "api_key": api_key,
        "bot": bot,
        "channel": channel,
        "is_large_file": is_large_file,
    }

    stored_file, created = StoredFile.objects.get_or_create(
        file_id=file_id,
        defaults=defaults,
    )

    if not created:
        if (stored_file.uploader_id != user.id or stored_file.channel_id != channel.id or
                (stored_file.message_id is not None and stored_file.message_id != int(message_id))):
            raise ValueError('Provider file identity conflicts with an existing record')
        update_fields = []
        if stored_file.message_id is None and message_id is not None:
            stored_file.message_id = message_id
            update_fields.append("message_id")
        if stored_file.api_key_id is None and api_key is not None:
            stored_file.api_key = api_key
            update_fields.append("api_key")
        if stored_file.bot is None and bot is not None:
            stored_file.bot = bot
            update_fields.append("bot")
        if stored_file.channel_id != channel.id:
            stored_file.channel = channel
            update_fields.append("channel")
        if stored_file.mime_type != mime_type:
            stored_file.mime_type = mime_type
            update_fields.append("mime_type")
        if stored_file.size_bytes != file_size:
            stored_file.size_bytes = file_size
            update_fields.append("size_bytes")
        if update_fields:
            stored_file.save(update_fields=update_fields)

    return stored_file, created


def upload_small_file_immediately(*, uploaded_file, mime_type, file_size, user, api_key, channel):
    used_user_client = False
    bot = None
    temp_file_path = None

    try:
        try:
            with tempfile.NamedTemporaryFile(delete=False) as temp_file:
                temp_file_path = temp_file.name
                directory = os.path.dirname(temp_file_path)
                for chunk in uploaded_file.chunks(chunk_size=DEFAULT_CHUNK_SIZE):
                    ensure_disk_capacity(directory, len(chunk))
                    temp_file.write(chunk)
        except OSError as exc:
            raise_if_disk_full(exc)
            raise
        try:
            file_id, message_id, bot = upload_file_with_bot_pool(temp_file_path, mime_type, channel.chat_id)
        except TelegramSendOutcomeUnknown:
            raise
        except Exception as bot_error:
            logger.warning(
                "Bot-pool upload failed for user_id=%s channel=%s, falling back to user client (%s)",
                user.id,
                channel.chat_id,
                type(bot_error).__name__,
            )
            file_id, message_id = upload_file_via_user_client(temp_file_path, uploaded_file.name, channel.chat_id)
            used_user_client = True

        return upsert_stored_file_record(
            file_id=file_id,
            message_id=message_id,
            uploaded_file=uploaded_file,
            mime_type=mime_type,
            file_size=file_size,
            user=user,
            api_key=api_key,
            bot=None if used_user_client else bot,
            channel=channel,
            is_large_file=False,
        )
    finally:
        if temp_file_path is not None:
            try:
                os.unlink(temp_file_path)
            except FileNotFoundError:
                pass


def mark_upload_job_failed(upload_job, message):
    upload_job.status = UploadJob.STATUS_FAILED
    upload_job.error_message = message
    upload_job.save(update_fields=['status', 'error_message', 'updated_at'])


def get_upload_stuck_reason(upload_job, celery_status=None, celery_error=None):
    if upload_job.stored_file_id:
        return None, None
    if upload_job.status == UploadJob.STATUS_FAILED and upload_job.error_message:
        if "Failed to queue upload" in upload_job.error_message:
            return STUCK_REASON_DISPATCH_FAILED, upload_job.error_message
        return None, None
    if not os.path.exists(upload_job.staged_path) and upload_job.status in {
        UploadJob.STATUS_PENDING,
        UploadJob.STATUS_FAILED,
    }:
        return STUCK_REASON_STAGED_FILE_MISSING, "The staged upload file is missing from the server."
    if upload_job.status == UploadJob.STATUS_PROCESSING:
        if upload_job.updated_at <= timezone.now() - timedelta(seconds=600):
            return 'processing_timeout', 'No completion recorded for at least 600 seconds; worker outcome is unknown.'
        return None, None
    if upload_job.status != UploadJob.STATUS_PENDING:
        return None, None
    if not upload_job.task_id:
        return STUCK_REASON_NOT_DISPATCHED, "The upload job was created but no Celery task id was recorded."
    threshold_seconds = getattr(settings, 'UPLOAD_PENDING_STUCK_SECONDS', 300)
    if upload_job.updated_at <= timezone.now() - timedelta(seconds=threshold_seconds):
        return (
            STUCK_REASON_PENDING_TIMEOUT,
            f"Upload has been pending for more than {threshold_seconds} seconds.",
        )
    return None, None


def upload_job_is_stuck(upload_job):
    reason, _detail = get_upload_stuck_reason(upload_job)
    return reason is not None


def get_celery_status(task_id):
    if not task_id:
        return "not_dispatched", None
    try:
        return AsyncResult(task_id).status, None
    except Exception as exc:
        logger.warning(
            "Upload status could not read Celery result for task %s: %s",
            task_id,
            exc,
            exc_info=True,
        )
        return "unavailable", str(exc)


class UploadIdempotencyConflict(ValueError):
    pass


class UploadChecksumMismatch(ValueError):
    pass


class UploadAdmissionRejected(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status

    def response(self):
        return JsonResponse({'error': str(self), 'status': 'error'}, status=self.status)


def _replay_upload_job(job, uploaded_file, api_key, staged_digest=None, expected_sha256=''):
    if job.idempotency_key.startswith('api:'):
        if job.api_key_id != api_key.pk or job.original_filename != uploaded_file.name or job.size_bytes != uploaded_file.size:
            raise UploadIdempotencyConflict
        if expected_sha256 and job.verification_evidence.get('server_sha256') != expected_sha256:
            raise UploadIdempotencyConflict
        if staged_digest is None:
            digest = sha256()
            for chunk in uploaded_file.chunks():
                digest.update(chunk)
            staged_digest = digest.hexdigest()
        if staged_digest != job.verification_evidence.get('server_sha256'):
            raise UploadIdempotencyConflict
    return job, SimpleNamespace(id=job.task_id)


def _check_api_receipt_identity(user, api_key, idempotency_key, filename, size, digest=None):
    if not idempotency_key.startswith('api:'):
        return
    receipt = ResumableUpload.objects.filter(user=user, request_key=uuid.UUID(idempotency_key[4:])).first()
    if receipt and (receipt.api_key_id != getattr(api_key, 'pk', None)
                    or receipt.original_filename != filename or receipt.expected_size_bytes != size
                    or (digest is not None and receipt.expected_sha256 != digest)):
        raise UploadIdempotencyConflict


def create_upload_job(*, uploaded_file, user, api_key, channel, mime_type, idempotency_key='', expected_sha256=''):
    if idempotency_key:
        existing = UploadJob.objects.filter(user=user, idempotency_key=idempotency_key).first()
        if existing:
            return _replay_upload_job(existing, uploaded_file, api_key, expected_sha256=expected_sha256)
    _check_api_receipt_identity(user, api_key, idempotency_key, uploaded_file.name, uploaded_file.size,
                                expected_sha256 or None)
    backend = get_staging_backend()
    backend_name = getattr(settings, 'UPLOAD_STAGING_BACKEND', 'filesystem')
    backend_kind = {
        'filesystem': StagedObject.BACKEND_FILESYSTEM,
        's3': StagedObject.BACKEND_S3,
    }.get(backend_name)
    if backend_kind is None:
        raise StagingError(f'Unsupported configured staging backend {backend_name!r}')
    try:
        staged = backend.write(uploaded_file.chunks(chunk_size=DEFAULT_CHUNK_SIZE))
        crashpoint('staging_written_before_job')
    except StagingCapacityError as exc:
        if idempotency_key:
            existing = UploadJob.objects.filter(user=user, idempotency_key=idempotency_key).first()
            if existing:
                return _replay_upload_job(existing, uploaded_file, api_key, expected_sha256=expected_sha256)
        raise UploadAdmissionRejected(UPLOAD_STORAGE_FULL_MESSAGE, 507) from exc
    logger.info(
        "Upload staged filename=%s size=%s user_id=%s api_key_id=%s key=%s",
        uploaded_file.name,
        uploaded_file.size,
        user.id,
        api_key.id if api_key else None,
        staged.key,
    )

    try:
        if staged.size_bytes != uploaded_file.size:
            raise StagingIntegrityError('Staged bytes differ in length from the upload source')
        if expected_sha256 and staged.sha256 != expected_sha256:
            raise UploadChecksumMismatch
        with transaction.atomic():
            if idempotency_key.startswith('api:'):
                # Serialize acceptance with API receipt creation for the same user.
                User.objects.select_for_update().get(pk=user.pk)
                _check_api_receipt_identity(user, api_key, idempotency_key, uploaded_file.name,
                                            staged.size_bytes, staged.sha256)
            SchedulingAccount.objects.select_for_update().get_or_create(
                account_key='global-upload', defaults={'service_class': SchedulingAccount.SERVICE_INTERACTIVE},
            )
            upload_job = UploadJob.objects.create(
                user=user,
                api_key=api_key,
                original_filename=uploaded_file.name,
                mime_type=mime_type,
                size_bytes=staged.size_bytes,
                staged_path=str(staged.path),
                channel=channel,
                phase=UploadJob.PHASE_QUEUED,
                phase_started_at=timezone.now(),
                task_id=str(uuid.uuid4()),
                idempotency_key=idempotency_key,
            )
            if UploadJob.objects.filter(status=UploadJob.STATUS_PENDING).count() > settings.UPLOAD_GLOBAL_PENDING_LIMIT:
                raise UploadAdmissionRejected('The upload queue is temporarily full. Try again later.', 429)
            retained_bytes = StagedObject.objects.exclude(state=StagedObject.STATE_DELETED).aggregate(
                size=Sum(Coalesce('actual_size_bytes', 'expected_size_bytes'), default=0),
            )['size']
            if retained_bytes + staged.size_bytes > settings.UPLOAD_STAGING_MAX_BYTES:
                raise UploadAdmissionRejected('Durable upload staging is temporarily full. Try again later.', 507)
            staged_record = StagedObject.objects.create(
                upload_job=upload_job,
                backend_kind=backend_kind,
                backend_alias=backend_name,
                object_key=staged.key,
                storage_domain=getattr(settings, 'UPLOAD_STAGING_DOMAIN', 'local'),
                expected_size_bytes=uploaded_file.size,
                actual_size_bytes=staged.size_bytes,
                sha256=staged.sha256,
                state=StagedObject.STATE_READY,
                acceptance_evidence={'received_size_bytes': staged.size_bytes, 'server_sha256': staged.sha256},
                accepted_at=timezone.now(),
                ready_at=timezone.now(),
            )
            upload_job.staged_object = staged_record
            upload_job.storage_receipt = {'backend': staged_record.backend_kind, 'key': staged_record.object_key}
            upload_job.verification_evidence = {'server_sha256': staged.sha256, 'size_bytes': staged.size_bytes}
            upload_job.save(update_fields=['staged_object', 'storage_receipt', 'verification_evidence', 'updated_at'])
            _attempt, outbox = create_attempt_and_outbox(upload_job.id)
        backend.settle(staged)
    except IntegrityError:
        # A concurrent completion of the same resumable receipt won the unique
        # key. Discard our duplicate staging object and return its job.
        try:
            backend.delete(staged)
        except StagingError:
            logger.exception("Unable to clean duplicate staged content key=%s", staged.key)
        if idempotency_key:
            existing = UploadJob.objects.filter(user=user, idempotency_key=idempotency_key).first()
            if existing:
                return _replay_upload_job(existing, uploaded_file, api_key, staged.sha256, expected_sha256)
        raise
    except Exception:
        # Receipt could not become an accepted job. Delete only this unreferenced object.
        try:
            backend.delete(staged)
        except StagingError:
            logger.exception("Unable to clean unaccepted staged content key=%s", staged.key)
        raise

    logger.info("Upload job created id=%s status=%s", upload_job.id, upload_job.status)
    try:
        # Keep the established dispatcher seam here. The outbox still gives us a
        # durable recovery path if the broker acknowledgement is lost.
        task = publish_outbox_entry(outbox.id, dispatcher=dispatch_upload_job)
    except Exception:
        # The job/outbox remain durable. The existing task identifier is enough for
        # the owner to poll a queued upload while the publisher retries later.
        logger.exception("Upload dispatch delayed job_id=%s outbox_id=%s", upload_job.id, outbox.id)
        task = SimpleNamespace(id=upload_job.task_id)
    if task is None:
        task = SimpleNamespace(id=upload_job.task_id)
    logger.info("Upload job dispatch requested id=%s task_id=%s", upload_job.id, task.id)
    return upload_job, task


def pending_upload_response(upload_job, task, message="Upload staged and processing"):
    return JsonResponse({
        "status": "pending",
        "task_id": task.id,
        "upload_id": upload_job.id,
        "message": message,
    }, status=202)


def upload_size_rejection(file_size):
    if file_size <= 0:
        return JsonResponse({
            'status': 'error',
            'code': 'file_empty',
            'error': 'Choose a file with at least one byte.',
        }, status=400)
    limit = upload_file_limit()
    if file_size <= limit:
        return None
    return JsonResponse({
        'status': 'error',
        'code': 'file_size_limit',
        'error': f'This deployment allows uploads of up to {limit:,} bytes.',
        'max_file_bytes': limit,
    }, status=400)


def retained_staging_exists(job):
    if not job.staged_object_id:
        return os.path.isfile(job.staged_path)
    source = job.staged_object
    verify_staging_location(source)
    try:
        get_staging_backend().stat(source.object_key)
    except StagingNotFoundError:
        return False
    return True


def retry_upload_job(upload_job):
    from core.features import enabled
    if not enabled('upload_retry'):
        raise ValueError('Upload retry is disabled')
    # Pre-operation jobs used only the legacy status field.
    if upload_job.status == UploadJob.STATUS_FAILED and upload_job.phase == UploadJob.PHASE_QUEUED:
        UploadJob.objects.filter(pk=upload_job.pk, phase=UploadJob.PHASE_QUEUED).update(
            phase=UploadJob.PHASE_FAILED,
        )
        upload_job.refresh_from_db()
    if upload_job.status != UploadJob.STATUS_FAILED or upload_job.phase != UploadJob.PHASE_FAILED:
        raise ValueError("Only failed uploads can be retried; active work must not be duplicated")
    if upload_job.reason_code in {'provider_outcome_unknown', 'worker_lease_expired'}:
        raise ValueError("This upload outcome is uncertain and requires review before any resend")
    if not retained_staging_exists(upload_job):
        raise FileNotFoundError("The staged upload file is missing and cannot be retried")

    with transaction.atomic():
        claimed = UploadJob.objects.filter(
            pk=upload_job.pk,
            status=UploadJob.STATUS_FAILED,
            phase=UploadJob.PHASE_FAILED,
        ).update(
            status=UploadJob.STATUS_PENDING,
            phase=UploadJob.PHASE_RETRY_WAIT,
            next_eligible_at=timezone.now(),
            task_id=str(uuid.uuid4()),
            error_message='',
            reason_code='',
            updated_at=timezone.now(),
        )
        if not claimed:
            raise ValueError("Another request already retried this upload")
        upload_job.refresh_from_db()
        _attempt, outbox = create_attempt_and_outbox(upload_job.pk)
    try:
        task = publish_outbox_entry(outbox.pk, dispatcher=dispatch_upload_job)
    except Exception as exc:
        logger.exception("Upload retry dispatch delayed job_id=%s staged_path=%s", upload_job.id, upload_job.staged_path)
        task = SimpleNamespace(id=upload_job.task_id)

    if task is None:
        task = SimpleNamespace(id=upload_job.task_id)
    logger.info("Upload job retried id=%s task_id=%s", upload_job.id, task.id)
    return task


def wants_direct_upload(request, file_size):
    """Allow an API caller to opt out of durable job staging for a small file."""
    return (
        request.GET.get('direct', '').lower() in {'1', 'true', 'yes'}
        and settings.UPLOAD_DIRECT_ENABLED
        and file_size <= min(settings.UPLOAD_DIRECT_MAX_BYTES, settings.BOT_UPLOAD_MAX_SIZE)
    )


def get_request_payload(request):
    content_type = request.headers.get("content-type", "")
    if "application/json" not in content_type:
        return request.POST
    try:
        return json.loads(request.body.decode("utf-8") or "{}")
    except (TypeError, ValueError, UnicodeDecodeError):
        return None


def coerce_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def parse_public_expiry(payload):
    expires_in_seconds = payload.get("expires_in_seconds")
    if expires_in_seconds not in (None, ""):
        try:
            seconds = int(expires_in_seconds)
        except (TypeError, ValueError):
            raise ValueError("expires_in_seconds must be an integer")
        if seconds <= 0 or seconds > 366 * 24 * 3600:
            raise ValueError("expires_in_seconds must be between 1 second and 366 days")
        return timezone.now() + timedelta(seconds=seconds)

    expires_at_value = payload.get("expires_at")
    if not expires_at_value:
        return None

    expires_at = parse_datetime(str(expires_at_value))
    if expires_at is None:
        raise ValueError("expires_at must be an ISO-8601 datetime")
    if timezone.is_naive(expires_at):
        expires_at = timezone.make_aware(expires_at, timezone.get_current_timezone())
    if expires_at <= timezone.now():
        raise ValueError("expires_at must be in the future")
    return expires_at


def csrf_check_failed(request) -> bool:
    middleware = CsrfViewMiddleware(lambda req: None)
    return middleware.process_view(request, None, (), {}) is not None


def get_api_key_from_request(request):
    """Use the same validated credential for policy and object checks."""
    from core.access import api_key
    return api_key(request)

@csrf_exempt
@require_http_methods(["POST"])
def upload_file_view(request):
    """Accept an API-key upload and return the durable job by default."""
    # Validate API key
    api_key = get_api_key_from_request(request)
    if not api_key:
        return JsonResponse({
            "error": "Invalid or missing API key",
            "status": "error"
        }, status=401)
    
    user = api_key.user
    
    # Update last used timestamp
    api_key.last_used = timezone.now()
    api_key.save(update_fields=['last_used'])

    idempotency_key = ''
    previous_job = None
    if 'Idempotency-Key' in request.headers:
        try:
            idempotency_key = f"api:{uuid.UUID(request.headers['Idempotency-Key'])}"
        except ValueError:
            return JsonResponse({'error': 'Idempotency-Key must be a UUID.'}, status=400)
        previous_job = UploadJob.objects.filter(user=user, idempotency_key=idempotency_key).first()

    parse_limit = upload_file_limit()
    if previous_job and previous_job.api_key_id == api_key.pk:
        parse_limit = max(parse_limit, previous_job.size_bytes)
    request.upload_parse_limit_bytes = parse_limit
    
    # Check if file was provided
    files = request.FILES
    if getattr(request, 'upload_storage_full', False):
        return UploadAdmissionRejected(UPLOAD_STORAGE_FULL_MESSAGE, 507).response()
    if getattr(request, 'upload_size_limit_exceeded', False):
        if previous_job:
            return JsonResponse({'error': 'The upload key is already in use for a different request.'}, status=409)
        return upload_size_rejection(parse_limit + 1)
    if 'file' not in files:
        return JsonResponse({
            "error": "No file provided",
            "status": "error"
        }, status=400)
    
    uploaded_file = files['file']
    file_size = uploaded_file.size

    rejection = upload_size_rejection(file_size)
    if rejection is not None:
        if idempotency_key:
            existing = UploadJob.objects.filter(user=user, idempotency_key=idempotency_key).first()
            if existing:
                try:
                    return pending_upload_response(*_replay_upload_job(existing, uploaded_file, api_key))
                except UploadIdempotencyConflict:
                    return JsonResponse({'error': 'The upload key is already in use for a different request.'}, status=409)
        return rejection
    
    # Get user's dining room and channel
    try:
        dining_member = DiningRoomMember.objects.get(user=user)
        dining_room = dining_member.dining_room
        channel = dining_room.current_channel
    except DiningRoomMember.DoesNotExist:
        return JsonResponse({
            "error": "User not assigned to a dining room",
            "status": "error"
        }, status=500)
    
    try:
        # Determine mime type
        mime_type, _ = mimetypes.guess_type(uploaded_file.name)
        if not mime_type:
            mime_type = 'application/octet-stream'
        
        if idempotency_key or not wants_direct_upload(request, file_size):
            upload_job, task = create_upload_job(
                uploaded_file=uploaded_file,
                user=user,
                api_key=api_key,
                channel=channel,
                mime_type=mime_type,
                idempotency_key=idempotency_key,
            )
            return pending_upload_response(upload_job, task)
        
        stored_file, created = upload_small_file_immediately(
            uploaded_file=uploaded_file,
            mime_type=mime_type,
            file_size=file_size,
            user=user,
            api_key=api_key,
            channel=channel,
        )
        # Attach request to build absolute URLs
        stored_file._request = request

        return JsonResponse({
            "status": "success",
            "file_id": stored_file.file_id,
            **build_file_payload(stored_file, request),
            "existing": not created,
        })
    except UploadIdempotencyConflict:
        return JsonResponse({'error': 'The upload key is already in use for a different request.'}, status=409)
    except UploadAdmissionRejected as exc:
        return exc.response()
    except StagingCapacityError:
        return UploadAdmissionRejected(UPLOAD_STORAGE_FULL_MESSAGE, 507).response()
    except ChatNotFoundError as e:
        return JsonResponse({
            "error": str(e),
            "status": "error"
        }, status=400)
    except Exception as e:
        logger.error("API upload failed (%s)", type(e).__name__)
        return JsonResponse({
            "error": "Unable to accept the upload.",
            "status": "error"
        }, status=500)

@require_http_methods(["GET"])
def list_files_api(request):
    """List files uploaded by the user owning the provided API key."""
    api_key = get_api_key_from_request(request)
    if not api_key:
        return JsonResponse({"error": "Invalid or missing API key", "status": "error"}, status=401)

    files_qs = StoredFile.objects.filter(uploader=api_key.user).select_related("api_key", "bot", "channel").order_by("-created_at")

    paged = 'limit' in request.GET or 'cursor' in request.GET
    next_cursor = None
    if paged:
        try:
            limit = int(request.GET.get('limit', 100))
            if not 1 <= limit <= 1000:
                raise ValueError
            files_qs = files_qs.order_by('-pk')
            if request.GET.get('cursor'):
                files_qs = files_qs.filter(pk__lt=int(request.GET['cursor']))
            page = list(files_qs[:limit + 1])
            if len(page) > limit:
                next_cursor = str(page[limit - 1].pk)
            files_qs = page[:limit]
        except (ValueError, OverflowError):
            return JsonResponse({'error': 'Invalid page parameters.'}, status=400)

    def payload(f):
        return {
            "file_id": f.file_id,
            "original_filename": f.original_filename,
            "mime_type": f.mime_type,
            "size_bytes": f.size_bytes,
            "created_at": f.created_at.isoformat(),
            **build_file_payload(f, request),
            "api_key_masked": mask_api_key_obj(f.api_key),
            "api_key_id": f.api_key_id,
        }

    if not paged:
        def stream():
            yield '{"status":"success","files":['
            prefix = ''
            for stored_file in files_qs.iterator(chunk_size=200):
                yield prefix + json.dumps(payload(stored_file))
                prefix = ','
            yield '],"next_cursor":null,"has_more":false}'

        return StreamingHttpResponse(stream(), content_type='application/json')

    items = [payload(stored_file) for stored_file in files_qs]
    return JsonResponse({"status": "success", "files": items, "next_cursor": next_cursor, "has_more": next_cursor is not None})


@login_required
@require_http_methods(["GET"])
def uploaded_files_page_json(request):
    """Session-authenticated JSON data for uploaded files page."""
    files_qs = StoredFile.objects.filter(uploader=request.user).select_related("api_key", "bot", "channel").order_by("-created_at")

    files = []
    for f in files_qs:
        files.append({
            "file_id": f.file_id,
            "original_filename": f.original_filename,
            "mime_type": f.mime_type,
            "size_bytes": f.size_bytes,
            "created_at": f.created_at.isoformat(),
            **build_file_payload(f, request),
            "api_key_masked": mask_api_key_obj(f.api_key),
            "api_key_name": f.api_key.name if f.api_key else None,
        })

    return JsonResponse({"files": files})


@login_required
@require_http_methods(["POST"])
def upload_file_session_view(request):
    """Session-authenticated upload endpoint for React frontend.

    Mirrors upload_file_view behavior while using request.user context instead of x-api-key.
    """
    user = request.user

    request.upload_parse_limit_bytes = upload_file_limit()
    files = request.FILES
    if getattr(request, 'upload_storage_full', False):
        return UploadAdmissionRejected(UPLOAD_STORAGE_FULL_MESSAGE, 507).response()
    if getattr(request, 'upload_size_limit_exceeded', False):
        return upload_size_rejection(request.upload_parse_limit_bytes + 1)
    if 'file' not in files:
        return JsonResponse({
            "error": "No file provided",
            "status": "error"
        }, status=400)

    uploaded_file = files['file']
    file_size = uploaded_file.size
    rejection = upload_size_rejection(file_size)
    if rejection is not None:
        return rejection

    try:
        dining_member = DiningRoomMember.objects.get(user=user)
        dining_room = dining_member.dining_room
        channel = dining_room.current_channel
    except DiningRoomMember.DoesNotExist:
        return JsonResponse({
            "error": "User not assigned to a dining room",
            "status": "error"
        }, status=403)

    try:
        mime_type, _ = mimetypes.guess_type(uploaded_file.name)
        if not mime_type:
            mime_type = 'application/octet-stream'

        upload_job, task = create_upload_job(
            uploaded_file=uploaded_file,
            user=user,
            api_key=None,
            channel=channel,
            mime_type=mime_type,
        )
        return pending_upload_response(upload_job, task)
    except UploadAdmissionRejected as exc:
        return exc.response()
    except ChatNotFoundError as e:
        return JsonResponse({
            "error": str(e),
            "status": "error"
        }, status=400)
    except Exception as e:
        logger.error("Session upload failed (%s)", type(e).__name__)
        return JsonResponse({
            "error": "Unable to accept the upload.",
            "status": "error"
        }, status=500)


def _resumable_channel_for_user(user):
    try:
        return DiningRoomMember.objects.select_related('dining_room__current_channel').get(user=user).dining_room.current_channel
    except DiningRoomMember.DoesNotExist as exc:
        raise PermissionError('User not assigned to a dining room') from exc


def _resumable_payload(upload):
    if upload.chunk_mode == ResumableUpload.MODE_SPLIT:
        from files.parts.views import payload as split_payload
        return split_payload(upload)
    payload = {
        'upload_id': str(upload.pk),
        'status': upload.status,
        'offset': upload.received_size_bytes,
        'size_bytes': upload.expected_size_bytes,
        'chunk_max_bytes': settings.UPLOAD_RESUMABLE_CHUNK_MAX_BYTES,
        'expires_at': upload.expires_at.isoformat(),
        'task_id': upload.upload_job.task_id if upload.upload_job_id else None,
        'job_id': upload.upload_job_id,
        # Additive capability fields; older clients ignore unknown keys.
        'supports_parallel_chunks': bool(settings.UPLOAD_RESUMABLE_PARALLEL_ENABLED),
        'max_parallel_chunks': settings.UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS,
        'chunk_mode': upload.chunk_mode,
    }
    if upload.chunk_mode == ResumableUpload.MODE_PARALLEL:
        ranges = ([[0, upload.expected_size_bytes]] if upload.upload_job_id
                  else parallel_chunks.normalize_ranges(upload.received_ranges))
        payload['received_ranges'] = ranges[:RECEIVED_RANGES_REPORT_LIMIT]
        payload['received_ranges_truncated'] = len(ranges) > RECEIVED_RANGES_REPORT_LIMIT
        payload['received_bytes'] = parallel_chunks.total_bytes(ranges)
    else:
        payload['received_bytes'] = upload.received_size_bytes
    if upload.expected_sha256:
        payload['sha256'] = upload.expected_sha256
    return payload


RECEIVED_RANGES_REPORT_LIMIT = 2048


def _resumable_summary(upload):
    """Owner-facing description of one unfinished receipt for resume prompts."""
    received = (parallel_chunks.total_bytes(upload.received_ranges)
                if upload.chunk_mode in (ResumableUpload.MODE_PARALLEL, ResumableUpload.MODE_SPLIT)
                else upload.received_size_bytes)
    return {
        'upload_id': str(upload.pk), 'filename': upload.original_filename,
        'size_bytes': upload.expected_size_bytes, 'received_bytes': received,
        'chunk_mode': upload.chunk_mode, 'expires_at': upload.expires_at.isoformat(),
        'created_at': upload.created_at.isoformat(),
    }


def _list_unfinished_resumable_uploads(user, api_key=None):
    receipts = _resumable_receipts(user, api_key).filter(
        status=ResumableUpload.STATUS_RECEIVING, upload_job__isnull=True, expires_at__gt=timezone.now(),
    ).order_by('-created_at')[:settings.UPLOAD_USER_PENDING_LIMIT]
    response = JsonResponse({'status': 'success', 'receipts': [_resumable_summary(item) for item in receipts]})
    response['Cache-Control'] = 'private, no-store'
    return response


def _resumable_receipts(user, api_key=None):
    receipts = ResumableUpload.objects.filter(user=user)
    if api_key is not None:
        return receipts.filter(api_key=api_key, request_key__isnull=False)
    return receipts.filter(request_key__isnull=True)


def _resumable_job_key(upload):
    return f'api:{upload.request_key}' if upload.request_key else f'resumable:{upload.pk}'


def _api_upload_identity_matches(job, api_key_id, filename, size, digest):
    return (job.api_key_id == api_key_id and job.original_filename == filename and job.size_bytes == size
            and job.verification_evidence.get('server_sha256') == digest)


def _resumable_conflict():
    return JsonResponse({'error': 'The upload key is already in use for a different request.',
                         'code': 'idempotency_conflict', 'status': 'error'}, status=409)


def _recover_accepted_resumable_job(upload):
    if upload.upload_job_id:
        if upload.request_key and not _api_upload_identity_matches(
                upload.upload_job, upload.api_key_id, upload.original_filename, upload.expected_size_bytes,
                upload.expected_sha256):
            raise UploadIdempotencyConflict
        if (upload.status != ResumableUpload.STATUS_COMPLETED or
                (upload.request_key and upload.received_size_bytes != upload.expected_size_bytes)):
            received = upload.expected_size_bytes if upload.request_key else upload.received_size_bytes
            ResumableUpload.objects.filter(pk=upload.pk, upload_job_id=upload.upload_job_id).update(
                status=ResumableUpload.STATUS_COMPLETED, received_size_bytes=received, updated_at=timezone.now(),
            )
            upload.status = ResumableUpload.STATUS_COMPLETED
            upload.received_size_bytes = received
        return
    job = UploadJob.objects.filter(user_id=upload.user_id, idempotency_key=_resumable_job_key(upload)).first()
    if job is None:
        return
    if upload.request_key and not _api_upload_identity_matches(
            job, upload.api_key_id, upload.original_filename, upload.expected_size_bytes, upload.expected_sha256):
        raise UploadIdempotencyConflict
    received = upload.expected_size_bytes if upload.request_key else upload.received_size_bytes
    updated = ResumableUpload.objects.filter(pk=upload.pk, upload_job__isnull=True).update(
        upload_job=job, status=ResumableUpload.STATUS_COMPLETED, received_size_bytes=received, updated_at=timezone.now(),
    )
    if updated:
        upload.upload_job = job
        upload.status = ResumableUpload.STATUS_COMPLETED
        upload.received_size_bytes = received
    else:
        upload.refresh_from_db()


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def create_resumable_upload(request):
    if request.method == 'GET':
        return _list_unfinished_resumable_uploads(request.user)
    return _create_resumable_upload(request, request.user)


@csrf_exempt
@never_cache
@require_http_methods(['GET', 'POST'])
def api_create_resumable_upload(request):
    api_key = get_api_key_from_request(request)
    if api_key is None:
        return JsonResponse({'error': 'Invalid or missing API key.', 'status': 'error'}, status=401)
    if request.method == 'GET':
        return _list_unfinished_resumable_uploads(api_key.user, api_key)
    return _create_resumable_upload(request, api_key.user, api_key)


def _dedup_check(request, user, api_key=None):
    if not upload_dedup.enabled():
        return JsonResponse({'error': 'Duplicate checks are turned off.', 'code': 'dedup_check_disabled', 'status': 'error'}, status=404)
    try:
        payload = json.loads(request.body or b'null')
        digest, size = upload_dedup.parse(payload)
    except (ValueError, UnicodeDecodeError) as exc:
        message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError) else 'Invalid JSON payload'
        return JsonResponse({'error': message, 'status': 'error'}, status=400)
    existing = upload_dedup.find_existing(user, digest, size, api_key)
    if existing is None:
        return JsonResponse({'exists': False})
    return JsonResponse({'exists': True, 'file_id': existing.file_id,
                         'filename': existing.display_name or existing.original_filename,
                         'size_bytes': existing.size_bytes})


@login_required
@never_cache
@require_http_methods(['POST'])
def upload_dedup_check(request):
    """Session check: does this account already store these exact bytes?"""
    return _dedup_check(request, request.user)


@csrf_exempt
@never_cache
@require_http_methods(['POST'])
def api_upload_dedup_check(request):
    """API-key check, limited to files uploaded with the same key."""
    api_key = get_api_key_from_request(request)
    if api_key is None:
        return JsonResponse({'error': 'Invalid or missing API key.', 'status': 'error'}, status=401)
    return _dedup_check(request, api_key.user, api_key)


def _create_resumable_upload(request, user, api_key=None):
    payload = get_request_payload(request)
    if payload is None:
        return JsonResponse({'error': 'Invalid JSON payload', 'status': 'error'}, status=400)
    request_key = None
    expected_sha256 = ''
    if api_key is not None:
        if request.content_type != 'application/json' or not isinstance(payload, dict):
            return JsonResponse({'error': 'A JSON object is required.', 'status': 'error'}, status=400)
        try:
            request_key = uuid.UUID(request.headers.get('Idempotency-Key', ''))
        except ValueError:
            return JsonResponse({'error': 'Idempotency-Key must be a UUID.', 'status': 'error'}, status=400)
        digest = payload.get('sha256')
        if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', digest):
            return JsonResponse({'error': 'A valid SHA-256 digest is required.', 'status': 'error'}, status=400)
        expected_sha256 = digest.lower()
        if (not isinstance(payload.get('filename'), str) or type(payload.get('size_bytes')) is not int):
            return JsonResponse({'error': 'filename and an integer size_bytes are required.', 'status': 'error'}, status=400)
    try:
        filename = str(payload['filename']).strip()
        expected_size = int(payload['size_bytes'])
    except (KeyError, TypeError, ValueError):
        return JsonResponse({'error': 'filename and size_bytes are required', 'status': 'error'}, status=400)
    if not filename or len(filename) > 255:
        return JsonResponse({'error': 'Invalid upload filename or size', 'status': 'error'}, status=400)
    if api_key is not None and (filename in {'.', '..'} or '/' in filename or '\\' in filename or not filename.isprintable()):
        return JsonResponse({'error': 'Invalid upload filename.', 'status': 'error'}, status=400)

    receipt_path = None
    try:
        with transaction.atomic():
            owner = User.objects.select_for_update().get(pk=user.pk)
            accepted_at = timezone.now()
            expires_at = accepted_at + timedelta(seconds=settings.UPLOAD_RESUMABLE_TTL_SECONDS)
            if api_key is not None:
                if not owner.is_active or not APIKey.objects.filter(pk=api_key.pk, user=user).update(last_used=accepted_at):
                    return JsonResponse({'error': 'Invalid or missing API key.', 'status': 'error'}, status=401)
                existing = ResumableUpload.objects.filter(user=user, request_key=request_key).first()
                if existing:
                    if (existing.api_key_id != api_key.pk or existing.original_filename != filename
                            or existing.expected_size_bytes != expected_size or existing.expected_sha256 != expected_sha256):
                        return _resumable_conflict()
                    if existing.chunk_mode == ResumableUpload.MODE_SPLIT:
                        if existing.status == ResumableUpload.STATUS_EXPIRED or (
                                existing.status == ResumableUpload.STATUS_RECEIVING and existing.expires_at <= accepted_at):
                            return JsonResponse({'error': 'Upload receipt has expired', 'status': 'error'}, status=410)
                        return JsonResponse(_resumable_payload(existing), status=200)
                    _recover_accepted_resumable_job(existing)
                    if not existing.upload_job_id and (existing.expires_at <= accepted_at or existing.status in (
                            ResumableUpload.STATUS_EXPIRED, ResumableUpload.STATUS_COMPLETED)):
                        return JsonResponse({'error': 'Upload receipt has expired', 'status': 'error'}, status=410)
                    return JsonResponse(_resumable_payload(existing), status=200)
                job = UploadJob.objects.filter(user=user, idempotency_key=f'api:{request_key}').first()
                if job:
                    if not _api_upload_identity_matches(job, api_key.pk, filename, expected_size, expected_sha256):
                        return _resumable_conflict()
                    upload = ResumableUpload.objects.create(
                        user=user, api_key=api_key, request_key=request_key, expected_sha256=expected_sha256,
                        channel=job.channel, original_filename=filename, mime_type=job.mime_type,
                        expected_size_bytes=expected_size, received_size_bytes=expected_size, receipt_path='',
                        status=ResumableUpload.STATUS_COMPLETED, upload_job=job, expires_at=expires_at,
                    )
                    return JsonResponse(_resumable_payload(upload), status=200)

            from files.parts import views as split_views
            from files.quota import quota_rejection
            split = split_views.split_requested(payload, user, expected_size)
            rejection = (split_views.size_rejection(user, expected_size) if split
                         else upload_size_rejection(expected_size)) or quota_rejection(user, expected_size)
            if rejection is not None:
                return rejection
            try:
                channel = _resumable_channel_for_user(user)
            except PermissionError as exc:
                return JsonResponse({'error': str(exc), 'status': 'error'}, status=403)
            active_receipts = ResumableUpload.objects.filter(
                user=user, upload_job__isnull=True, expires_at__gt=accepted_at,
                status__in=[ResumableUpload.STATUS_RECEIVING, ResumableUpload.STATUS_FINALIZING],
            )
            active = active_receipts.exclude(chunk_mode=ResumableUpload.MODE_SPLIT).aggregate(
                receipts=Count('pk'), size=Sum('expected_size_bytes', default=0))
            # A split receipt holds at most its window of parts in staging.
            window_bytes = settings.UPLOAD_PART_WINDOW * settings.UPLOAD_PART_SIZE_BYTES
            split_receipts = active_receipts.filter(chunk_mode=ResumableUpload.MODE_SPLIT).count()
            active['receipts'] += split_receipts
            active['size'] += split_receipts * window_bytes
            if (active['receipts'] >= settings.UPLOAD_USER_PENDING_LIMIT
                    or active['size'] + (min(expected_size, window_bytes) if split else expected_size)
                    > settings.UPLOAD_USER_ACTIVE_BYTES):
                return JsonResponse({'error': 'Your unfinished uploads have reached the receipt limit.'}, status=429)

            receipt_dir = settings.UPLOAD_RESUMABLE_DIR
            os.makedirs(receipt_dir, exist_ok=True)
            ensure_disk_capacity(receipt_dir, 0)
            if split:
                receipt_path = os.path.join(receipt_dir, f'{uuid.uuid4().hex}.parts')
                os.mkdir(receipt_path)
            else:
                receipt_path = os.path.join(receipt_dir, f'{uuid.uuid4().hex}.part')
                with open(receipt_path, 'xb'):
                    pass
            upload = ResumableUpload.objects.create(
                user=user,
                api_key=api_key,
                request_key=request_key,
                expected_sha256=expected_sha256,
                channel=channel,
                original_filename=filename,
                mime_type=str(payload.get('mime_type') or 'application/octet-stream')[:100],
                expected_size_bytes=expected_size,
                receipt_path=receipt_path,
                expires_at=expires_at,
                chunk_mode=(ResumableUpload.MODE_SPLIT if split else ResumableUpload.MODE_PARALLEL
                            if payload.get('parallel') is True and settings.UPLOAD_RESUMABLE_PARALLEL_ENABLED
                            else ResumableUpload.MODE_SEQUENTIAL),
                part_size=split_views.config.part_size() if split else None,
                part_window=split_views.config.part_window() if split else None,
            )
            if split:
                from files.parts.pipeline import create_parts
                create_parts(upload)
    except UploadIdempotencyConflict:
        return _resumable_conflict()
    except StagingCapacityError:
        return UploadAdmissionRejected(UPLOAD_STORAGE_FULL_MESSAGE, 507).response()
    except OSError as exc:
        if receipt_path and os.path.isdir(receipt_path):
            shutil.rmtree(receipt_path, ignore_errors=True)
        elif receipt_path:
            remove_resumable_receipt_bytes(receipt_path)
        try:
            raise_if_disk_full(exc)
        except StagingCapacityError:
            return UploadAdmissionRejected(UPLOAD_STORAGE_FULL_MESSAGE, 507).response()
        raise
    except Exception:
        if receipt_path and os.path.isdir(receipt_path):
            shutil.rmtree(receipt_path, ignore_errors=True)
        elif receipt_path and os.path.exists(receipt_path):
            os.unlink(receipt_path)
        raise
    return JsonResponse(_resumable_payload(upload), status=201)


@login_required
@require_http_methods(['HEAD', 'PATCH', 'GET', 'DELETE'])
def resumable_upload_chunk(request, upload_id):
    return _resumable_upload_chunk(request, upload_id, request.user)


@csrf_exempt
@never_cache
@require_http_methods(['HEAD', 'PATCH', 'GET', 'DELETE'])
def api_resumable_upload_chunk(request, upload_id):
    api_key = get_api_key_from_request(request)
    if api_key is None:
        return JsonResponse({'error': 'Invalid or missing API key.', 'status': 'error'}, status=401)
    return _resumable_upload_chunk(request, upload_id, api_key.user, api_key)


def _resumable_upload_chunk(request, upload_id, user, api_key=None):
    receipts = _resumable_receipts(user, api_key)
    try:
        upload = receipts.select_related('upload_job').get(pk=upload_id)
    except ResumableUpload.DoesNotExist:
        return JsonResponse({'error': 'Upload receipt not found', 'status': 'error'}, status=404)
    if upload.chunk_mode == ResumableUpload.MODE_SPLIT:
        from files.parts.views import receipt_request
        return receipt_request(request, receipts, upload, api_key)
    try:
        if (api_key is not None or request.method in ('HEAD', 'GET')
                or upload.status != ResumableUpload.STATUS_RECEIVING):
            _recover_accepted_resumable_job(upload)
    except UploadIdempotencyConflict:
        return _resumable_conflict()
    if not upload.upload_job_id and upload.status == ResumableUpload.STATUS_COMPLETED:
        return JsonResponse({'error': 'The accepted upload is no longer retained.', 'status': 'error'}, status=410)
    # A completed receipt remains a pointer to its durable job after byte TTL.
    if not upload.upload_job_id and (upload.expires_at <= timezone.now() or upload.status == ResumableUpload.STATUS_EXPIRED):
        updated = receipts.filter(pk=upload_id, upload_job__isnull=True).update(
            status=ResumableUpload.STATUS_EXPIRED, updated_at=timezone.now(),
        )
        if updated:
            upload.status = ResumableUpload.STATUS_EXPIRED
            try:
                _recover_accepted_resumable_job(upload)
            except UploadIdempotencyConflict:
                return _resumable_conflict()
        else:
            upload.refresh_from_db()
        if not upload.upload_job_id:
            return JsonResponse({'error': 'Upload receipt has expired', 'status': 'error'}, status=410)
    if request.method == 'HEAD':
        response = HttpResponse(status=204)
        response['Upload-Offset'] = str(upload.received_size_bytes)
        response['Upload-Length'] = str(upload.expected_size_bytes)
        response['Upload-Status'] = upload.status
        response['Upload-Task-Id'] = upload.upload_job.task_id if upload.upload_job_id else ''
        response['Upload-Job-Id'] = str(upload.upload_job_id) if upload.upload_job_id else ''
        response['Upload-Chunk-Max-Bytes'] = str(settings.UPLOAD_RESUMABLE_CHUNK_MAX_BYTES)
        response['Upload-Chunk-Mode'] = upload.chunk_mode
        response['Upload-Max-Parallel-Chunks'] = str(settings.UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS)
        response['Upload-Received-Bytes'] = str(_resumable_payload(upload)['received_bytes'])
        if upload.expected_sha256:
            response['Upload-SHA256'] = upload.expected_sha256
        response['Cache-Control'] = 'private, no-store'
        return response
    if request.method == 'GET':
        response = JsonResponse(_resumable_payload(upload))
        response['Upload-Offset'] = str(upload.received_size_bytes)
        response['Cache-Control'] = 'private, no-store'
        return response
    if request.method == 'DELETE':
        return _discard_resumable_upload(receipts, upload)
    if upload.upload_job_id or upload.status != ResumableUpload.STATUS_RECEIVING:
        if api_key is not None:
            response = JsonResponse(_resumable_payload(upload), status=409)
            response['Upload-Offset'] = str(upload.received_size_bytes)
            return response
        return JsonResponse({'error': 'This upload is no longer receiving chunks', 'status': 'error'}, status=409)
    if api_key is not None and request.content_type != 'application/offset+octet-stream':
        return JsonResponse({'error': 'Upload chunks must use application/offset+octet-stream.', 'status': 'error'}, status=415)
    try:
        requested_offset = int(request.headers.get('Upload-Offset', ''))
    except ValueError:
        return JsonResponse({'error': 'Upload-Offset header is required', 'status': 'error'}, status=400)
    # Released SDKs send one chunk at a time and may not expect a refusal here:
    # sequential chunks count towards the user's total but are always admitted.
    with chunk_slots.hold(upload.user_id, settings.UPLOAD_USER_MAX_PARALLEL_CHUNKS,
                          refuse=upload.chunk_mode == ResumableUpload.MODE_PARALLEL) as admitted:
        if not admitted:
            return user_chunks_busy(upload)
        return _receive_resumable_chunk(request, receipts, upload, api_key, requested_offset)


def user_chunks_busy(upload):
    """Refused before the body was read; the client waits and resends the chunk."""
    return _chunk_error(upload, 'too_many_user_chunks',
                        'You have several uploads sending at once; this chunk will be accepted shortly.',
                        429, Retry_After='1')


def _receive_resumable_chunk(request, receipts, upload, api_key, requested_offset):
    chunk = request.read(settings.UPLOAD_RESUMABLE_CHUNK_MAX_BYTES + 1)
    if not chunk or len(chunk) > settings.UPLOAD_RESUMABLE_CHUNK_MAX_BYTES:
        return JsonResponse({'error': 'Invalid or oversized upload chunk', 'status': 'error'}, status=400)
    if upload.chunk_mode == ResumableUpload.MODE_PARALLEL:
        return _parallel_upload_chunk(receipts, upload, requested_offset, chunk)
    with transaction.atomic():
        try:
            upload = receipts.select_for_update().get(pk=upload.pk)
        except ResumableUpload.DoesNotExist:
            return JsonResponse({'error': 'Upload receipt not found', 'status': 'error'}, status=404)
        if api_key is not None:
            try:
                _recover_accepted_resumable_job(upload)
            except UploadIdempotencyConflict:
                return _resumable_conflict()
        if not upload.upload_job_id and upload.expires_at <= timezone.now():
            return JsonResponse({'error': 'Upload receipt has expired', 'status': 'error'}, status=410)
        if upload.upload_job_id or upload.status != ResumableUpload.STATUS_RECEIVING:
            if api_key is not None:
                response = JsonResponse(_resumable_payload(upload), status=409)
                response['Upload-Offset'] = str(upload.received_size_bytes)
                return response
            return JsonResponse({'error': 'This upload is no longer receiving chunks', 'status': 'error'}, status=409)
        actual_offset = os.path.getsize(upload.receipt_path) if os.path.exists(upload.receipt_path) else 0
        if actual_offset != upload.received_size_bytes:
            upload.received_size_bytes = actual_offset
            upload.save(update_fields=['received_size_bytes', 'updated_at'])
        if requested_offset != actual_offset:
            response = JsonResponse(_resumable_payload(upload), status=409)
            response['Upload-Offset'] = str(actual_offset)
            return response
        if actual_offset + len(chunk) > upload.expected_size_bytes:
            return JsonResponse({'error': 'Chunk exceeds declared upload size', 'status': 'error'}, status=413)
        receipt_directory = os.path.dirname(upload.receipt_path) or '.'
        if shutil.disk_usage(receipt_directory).free - len(chunk) < settings.UPLOAD_DISK_MIN_FREE_BYTES:
            return JsonResponse({'error': 'Upload receipt storage is temporarily full.'}, status=507)
        try:
            with open(upload.receipt_path, 'ab') as target:
                target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
        except OSError as exc:
            try:
                raise_if_disk_full(exc)
            except StagingCapacityError:
                return JsonResponse({'error': 'Upload receipt storage is temporarily full.'}, status=507)
            raise
        crashpoint('sequential_chunk_appended_before_commit')
        upload.received_size_bytes = actual_offset + len(chunk)
        upload.save(update_fields=['received_size_bytes', 'updated_at'])
    response = JsonResponse(_resumable_payload(upload))
    response['Upload-Offset'] = str(upload.received_size_bytes)
    return response


def _chunk_error(upload, code, message, status, **headers):
    body = {'error': message, 'code': code, 'status': 'error'}
    if upload is not None:
        body = {**_resumable_payload(upload), **body}
    response = JsonResponse(body, status=status)
    if upload is not None:
        response['Upload-Offset'] = str(upload.received_size_bytes)
    for name, value in headers.items():
        response[name.replace('_', '-')] = value
    return response


def _parallel_upload_chunk(receipts, upload, offset, chunk, *, write=None, respond=None):
    """Accept one chunk at any offset; see files/parallel_chunks.py for the protocol.

    Split receipts (files/parts/views.py) pass their own writer and payload.
    """
    write = write or (lambda current, start_at, data: parallel_chunks.write_at(current.receipt_path, start_at, data))
    payload_of = respond or _resumable_payload
    start, end = offset, offset + len(chunk)
    if start < 0:
        return _chunk_error(upload, 'invalid_range', 'Upload-Offset must not be negative.', 400)
    if end > upload.expected_size_bytes:
        return JsonResponse({'error': 'Chunk exceeds declared upload size', 'status': 'error'}, status=413)
    try:
        reservation = parallel_chunks.reserve(receipts, upload.pk, start, end,
                                              max_parallel=settings.UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS)
    except parallel_chunks.ChunkContention:
        return _chunk_error(upload, 'receipt_busy', 'The upload is busy; retry this chunk.', 503, Retry_After='1')
    current = reservation.upload
    if reservation.outcome == 'missing':
        return JsonResponse({'error': 'Upload receipt not found', 'status': 'error'}, status=404)
    if reservation.outcome == 'closed':
        if current.upload_job_id or current.status != ResumableUpload.STATUS_RECEIVING:
            return _chunk_error(current, 'not_receiving', 'This upload is no longer receiving chunks', 409)
        return JsonResponse({'error': 'Upload receipt has expired', 'status': 'error'}, status=410)
    if reservation.outcome == 'duplicate':
        # A retried chunk whose bytes are already durable is acknowledged as-is.
        response = JsonResponse({**payload_of(current), 'chunk': 'duplicate'})
        response['Upload-Offset'] = str(current.received_size_bytes)
        return response
    if reservation.outcome == 'conflict':
        return _chunk_error(current, 'range_conflict',
                            'This chunk overlaps bytes already received with different boundaries.', 409)
    if reservation.outcome == 'in_flight':
        return _chunk_error(current, 'range_in_flight', 'Another request is writing these bytes; retry shortly.',
                            409, Retry_After='1')
    if reservation.outcome == 'busy':
        return _chunk_error(current, 'too_many_parallel_chunks',
                            'Too many chunks of this upload are in flight; retry shortly.', 429, Retry_After='1')
    token = reservation.token
    crashpoint('chunk_reserved_before_write')
    try:
        if not parallel_chunks.has_room(current.receipt_path, len(chunk)):
            parallel_chunks.release(receipts, current.pk, token)
            return JsonResponse({'error': 'Upload receipt storage is temporarily full.'}, status=507)
        write(current, start, chunk)
    except FileNotFoundError:
        parallel_chunks.release(receipts, current.pk, token)
        return JsonResponse({'error': 'Upload receipt has expired', 'status': 'error'}, status=410)
    except OSError as exc:
        parallel_chunks.release(receipts, current.pk, token)
        try:
            raise_if_disk_full(exc)
        except StagingCapacityError:
            return JsonResponse({'error': 'Upload receipt storage is temporarily full.'}, status=507)
        raise
    except BaseException:
        parallel_chunks.release(receipts, current.pk, token)
        raise
    crashpoint('chunk_written_before_commit')
    try:
        committed = parallel_chunks.commit(receipts, current.pk, token, start, end)
    except parallel_chunks.ChunkContention:
        parallel_chunks.release(receipts, current.pk, token)
        return _chunk_error(current, 'receipt_busy', 'The upload is busy; retry this chunk.', 503, Retry_After='1')
    if committed is None:
        latest = receipts.filter(pk=current.pk).first()
        if latest is None:
            return JsonResponse({'error': 'Upload receipt not found', 'status': 'error'}, status=404)
        return _chunk_error(latest, 'receipt_changed',
                            'The upload changed while this chunk was written; check received ranges.', 409)
    crashpoint('chunk_committed_before_response')
    response = JsonResponse(payload_of(committed))
    response['Upload-Offset'] = str(committed.received_size_bytes)
    return response


def _discard_resumable_upload(receipts, upload):
    """Let an owner abandon unfinished bytes; accepted uploads are never touched."""
    with transaction.atomic():
        try:
            upload = receipts.select_for_update().get(pk=upload.pk)
        except ResumableUpload.DoesNotExist:
            return JsonResponse({'error': 'Upload receipt not found', 'status': 'error'}, status=404)
        if upload.upload_job_id or upload.status in (ResumableUpload.STATUS_COMPLETED,
                                                      ResumableUpload.STATUS_FINALIZING):
            return _chunk_error(upload, 'not_receiving', 'This upload was already accepted and cannot be discarded.', 409)
        upload.status = ResumableUpload.STATUS_EXPIRED
        upload.expires_at = min(upload.expires_at, timezone.now())
        upload.inflight_ranges = []
        upload.range_version += 1
        upload.save(update_fields=['status', 'expires_at', 'inflight_ranges', 'range_version', 'updated_at'])
        receipt_path = upload.receipt_path
    if receipt_path and remove_resumable_receipt_bytes(receipt_path):
        receipts.filter(pk=upload.pk, receipt_path=receipt_path).update(receipt_path='')
    return HttpResponse(status=204)


@login_required
@require_http_methods(['POST'])
def complete_resumable_upload(request, upload_id):
    return _complete_resumable_upload(request, upload_id, request.user)


@csrf_exempt
@never_cache
@require_http_methods(['POST'])
def api_complete_resumable_upload(request, upload_id):
    api_key = get_api_key_from_request(request)
    if api_key is None:
        return JsonResponse({'error': 'Invalid or missing API key.', 'status': 'error'}, status=401)
    return _complete_resumable_upload(request, upload_id, api_key.user, api_key)


def _reset_resumable_checksum_mismatch(receipts, upload_id, finalizing_version=None):
    try:
        with transaction.atomic():
            upload = receipts.select_for_update().get(pk=upload_id)
            _recover_accepted_resumable_job(upload)
            if upload.upload_job_id:
                return JsonResponse(_resumable_payload(upload), status=202)
            if upload.status == ResumableUpload.STATUS_COMPLETED:
                return JsonResponse({'error': 'The accepted upload is no longer retained.', 'status': 'error'}, status=410)
            if upload.expires_at <= timezone.now() or upload.status == ResumableUpload.STATUS_EXPIRED:
                return JsonResponse({'error': 'Upload receipt has expired', 'status': 'error'}, status=410)
            if finalizing_version is not None and upload.range_version != finalizing_version:
                # The receipt changed after this finalize marked it (another finalize
                # already reset it and a new round may be recording bytes): report the
                # mismatch without discarding the newer round.
                response = JsonResponse({**_resumable_payload(upload), 'code': 'checksum_mismatch',
                                         'error': 'Uploaded bytes did not match the expected SHA-256. Retry the original file.'},
                                        status=409)
                response['Upload-Offset'] = str(upload.received_size_bytes)
                return response
            with open(upload.receipt_path, 'wb') as target:
                target.flush()
                os.fsync(target.fileno())
            upload.received_size_bytes = 0
            upload.status = ResumableUpload.STATUS_RECEIVING
            upload.received_ranges = []
            upload.inflight_ranges = []
            upload.range_version += 1
            upload.save(update_fields=['received_size_bytes', 'status', 'received_ranges', 'inflight_ranges',
                                       'range_version', 'updated_at'])
    except ResumableUpload.DoesNotExist:
        return JsonResponse({'error': 'Upload receipt not found', 'status': 'error'}, status=404)
    except UploadIdempotencyConflict:
        return _resumable_conflict()
    except OSError as exc:
        try:
            raise_if_disk_full(exc)
        except StagingCapacityError:
            return UploadAdmissionRejected(UPLOAD_STORAGE_FULL_MESSAGE, 507).response()
        return JsonResponse({'error': 'Unable to reset the upload receipt. Retry later.', 'status': 'error'}, status=500)
    response = JsonResponse({**_resumable_payload(upload), 'code': 'checksum_mismatch',
                             'error': 'Uploaded bytes did not match the expected SHA-256. Retry the original file.'}, status=409)
    response['Upload-Offset'] = '0'
    return response


def _finalize_digest(request):
    """Optional client SHA-256 sent at completion (browser streams hash while sending)."""
    if 'application/json' not in request.headers.get('content-type', ''):
        return '', None
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (TypeError, ValueError, UnicodeDecodeError):
        return '', JsonResponse({'error': 'Invalid JSON payload', 'status': 'error'}, status=400)
    digest = payload.get('sha256') if isinstance(payload, dict) else None
    if digest in (None, ''):
        return '', None
    if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', digest):
        return '', JsonResponse({'error': 'sha256 must be a 64-character hex digest.', 'status': 'error'}, status=400)
    return digest.lower(), None


def _complete_resumable_upload(request, upload_id, user, api_key=None):
    receipts = _resumable_receipts(user, api_key)
    client_digest, invalid = _finalize_digest(request)
    if invalid is not None:
        return invalid
    finalizing_version = None
    if receipts.filter(pk=upload_id, chunk_mode=ResumableUpload.MODE_SPLIT).exists():
        from files.parts.views import complete as complete_split
        return complete_split(receipts, upload_id, client_digest)
    try:
        with transaction.atomic():
            upload = receipts.select_for_update().get(pk=upload_id)
            _recover_accepted_resumable_job(upload)
            if upload.upload_job_id:
                return JsonResponse(_resumable_payload(upload), status=202)
            if upload.status == ResumableUpload.STATUS_COMPLETED:
                return JsonResponse({'error': 'The accepted upload is no longer retained.', 'status': 'error'}, status=410)
            if api_key is not None:
                if upload.expires_at <= timezone.now() or upload.status == ResumableUpload.STATUS_EXPIRED:
                    return JsonResponse({'error': 'Upload receipt has expired', 'status': 'error'}, status=410)
                if upload.received_size_bytes != upload.expected_size_bytes:
                    response = JsonResponse({**_resumable_payload(upload), 'error': 'Upload is incomplete.'}, status=409)
                    response['Upload-Offset'] = str(upload.received_size_bytes)
                    return response
            if upload.expires_at <= timezone.now() or upload.received_size_bytes != upload.expected_size_bytes:
                if upload.chunk_mode == ResumableUpload.MODE_PARALLEL:
                    return _chunk_error(upload, 'incomplete', 'Upload is incomplete or expired', 409)
                return JsonResponse({'error': 'Upload is incomplete or expired', 'status': 'error'}, status=409)
            rejection = upload_size_rejection(upload.expected_size_bytes)
            if rejection is not None:
                return rejection
            try:
                actual_size = os.path.getsize(upload.receipt_path)
            except FileNotFoundError:
                actual_size = 0
            parallel = upload.chunk_mode == ResumableUpload.MODE_PARALLEL
            if parallel and actual_size >= upload.expected_size_bytes and parallel_chunks.missing_ranges(
                    upload.received_ranges, upload.expected_size_bytes):
                response = JsonResponse({**_resumable_payload(upload), 'error': 'Upload is incomplete.'}, status=409)
                response['Upload-Offset'] = str(upload.received_size_bytes)
                return response
            if actual_size < upload.expected_size_bytes:
                upload.received_size_bytes = actual_size
                upload.status = ResumableUpload.STATUS_RECEIVING
                update_fields = ['received_size_bytes', 'status', 'updated_at']
                if parallel:
                    # Only bytes still present on disk may stay recorded.
                    upload.received_ranges = parallel_chunks.clip_ranges(upload.received_ranges, actual_size)
                    upload.received_size_bytes = parallel_chunks.contiguous_prefix(upload.received_ranges)
                    upload.range_version += 1
                    update_fields += ['received_ranges', 'range_version']
                upload.save(update_fields=update_fields)
                response = JsonResponse({
                    **_resumable_payload(upload),
                    'error': 'Some staged bytes are missing. Resume from the saved upload position.',
                }, status=409)
                response['Upload-Offset'] = str(actual_size)
                return response
            if actual_size > upload.expected_size_bytes:
                return JsonResponse({'error': 'Receipt bytes exceed the declared upload size.'}, status=409)
            upload.status = ResumableUpload.STATUS_FINALIZING
            upload.inflight_ranges = []
            upload.range_version += 1
            upload.save(update_fields=['status', 'inflight_ranges', 'range_version', 'updated_at'])
            finalizing_version = upload.range_version
        crashpoint('finalize_marked_before_staging')
        receipt_path = upload.receipt_path
        try:
            handle = open(receipt_path, 'rb')
        except FileNotFoundError:
            upload.refresh_from_db()
            if upload.upload_job_id:
                return JsonResponse(_resumable_payload(upload), status=202)
            raise
        with handle:
            source = File(handle, name=upload.original_filename)
            if source.size != upload.expected_size_bytes:
                if upload.expected_sha256:
                    raise UploadChecksumMismatch
                raise StagingIntegrityError('Receipt size changed before staging.')
            upload_job, task = create_upload_job(
                uploaded_file=source, user=upload.user,
                api_key=api_key, channel=upload.channel, mime_type=upload.mime_type,
                idempotency_key=_resumable_job_key(upload),
                # API receipts fix their digest at creation; browser receipts may
                # send the digest they computed while streaming at completion.
                expected_sha256=upload.expected_sha256 or client_digest,
            )
        crashpoint('finalize_staged_before_link')
        with transaction.atomic():
            upload = receipts.select_for_update().get(pk=upload_id)
            already_linked = bool(upload.upload_job_id)
            if not already_linked:
                upload.upload_job = upload_job
                upload.status = ResumableUpload.STATUS_COMPLETED
                upload.save(update_fields=['upload_job', 'status', 'updated_at'])
        crashpoint('finalize_linked_before_cleanup')
        if remove_resumable_receipt_bytes(receipt_path):
            ResumableUpload.objects.filter(pk=upload_id, receipt_path=receipt_path).update(receipt_path='')
        if already_linked:
            return JsonResponse(_resumable_payload(upload), status=202)
        return pending_upload_response(upload_job, task)
    except ResumableUpload.DoesNotExist:
        return JsonResponse({'error': 'Upload receipt not found', 'status': 'error'}, status=404)
    except UploadIdempotencyConflict:
        return _resumable_conflict()
    except UploadChecksumMismatch:
        return _reset_resumable_checksum_mismatch(receipts, upload_id, finalizing_version)
    except UploadAdmissionRejected as exc:
        receipts.filter(
            pk=upload_id, upload_job__isnull=True, status=ResumableUpload.STATUS_FINALIZING,
        ).update(status=ResumableUpload.STATUS_RECEIVING, updated_at=timezone.now())
        return exc.response()
    except Exception:
        logger.exception('Unable to finalize resumable upload id=%s', upload_id)
        return JsonResponse({'error': 'Unable to finalize upload; retry finalization.', 'status': 'error'}, status=500)

@require_http_methods(["GET"])
@safe_file_response
def view_file(request, file_id):
    """
    View a file (display in browser) using file_id.

    Private files require the owning session or API key. Public files may be
    viewed anonymously; public files with an expiry require a signed token.
    """
    api_key = get_api_key_from_request(request)
    
    # Get file from database
    try:
        stored_file = StoredFile.objects.get(file_id=file_id)
    except StoredFile.DoesNotExist:
        return JsonResponse({
            "error": "File not found",
            "status": "error"
        }, status=404)
    
    if not can_access_file(request, stored_file, "view", api_key):
        return JsonResponse({
            "error": "You don't have permission to access this file",
            "status": "error"
        }, status=403)

    try:
        requested_range = parse_byte_range(request.headers.get('Range'), stored_file.size_bytes)
    except UnsatisfiableRange:
        response = HttpResponse(status=416)
        response['Content-Range'] = f'bytes */{stored_file.size_bytes}'
        response['Accept-Ranges'] = 'bytes'
        return response
    
    # Get file from Telegram
    try:
        return build_storage_stream_response(
            stored_file,
            requested_range,
            as_attachment=False,
            bot_timeout=(5, 60),
        )
    
    except Exception as e:
        logger.error('View from storage failed file=%s method=%s error=%s',
                     stored_file.pk, resolve_upload_method(stored_file), failure_kind(e))
        return JsonResponse({
            "error": "Unable to retrieve file from storage",
            "status": "error"
        }, status=500)

@require_http_methods(["GET"])
@safe_file_response
def download_file(request, file_id):
    """
    Download a file from Telegram.

    Private files require the owning session or API key. Public files may be
    downloaded anonymously; public files with an expiry require a signed token.
    """
    api_key = get_api_key_from_request(request)
    try:
        stored_file = StoredFile.objects.get(file_id=file_id)
    except StoredFile.DoesNotExist:
        return HttpResponseNotFound("File not found")

    if not can_access_file(request, stored_file, "download", api_key):
        return JsonResponse({
            "error": "You don't have permission to access this file",
            "status": "error"
        }, status=403)

    digest = stored_file.upload_jobs.filter(status=UploadJob.STATUS_SUCCESS,
        staged_object__actual_size_bytes=stored_file.size_bytes).values_list('staged_object__sha256', flat=True).first()
    if not digest and getattr(stored_file, 'part_count', 1) > 1:
        digest = stored_file.content_sha256
    etag = f'"sha256-{digest}"' if digest and re.fullmatch('[0-9a-f]{64}', digest) else None
    requested = request.headers.get('Range')
    if 'If-Range' in request.headers and request.headers['If-Range'] != etag:
        requested = None
    try:
        requested_range = parse_byte_range(requested, stored_file.size_bytes)
    except UnsatisfiableRange:
        response = HttpResponse(status=416)
        response['Content-Range'] = f'bytes */{stored_file.size_bytes}'
        response['Accept-Ranges'] = 'bytes'
        if etag:
            response['ETag'] = etag
        return response
    
    try:
        response = build_storage_stream_response(
            stored_file,
            requested_range,
            as_attachment=True,
            bot_timeout=300,
        )
        if etag:
            response['ETag'] = etag
        return response
    
    except ChatNotFoundError as e:
        return HttpResponseServerError('Storage channel unavailable')
    except Exception as e:
        logger.error('Download from storage failed file=%s method=%s error=%s',
                     stored_file.pk, resolve_upload_method(stored_file), failure_kind(e))
        return HttpResponseServerError('Unable to download file from storage')


@csrf_exempt
@require_http_methods(["POST"])
def update_file_sharing(request, file_id):
    """Update per-file public sharing settings for the owner."""
    api_key = get_api_key_from_request(request)
    if not api_key and csrf_check_failed(request):
        return JsonResponse({"error": "CSRF verification failed", "status": "error"}, status=403)

    try:
        stored_file = StoredFile.objects.get(file_id=file_id)
    except StoredFile.DoesNotExist:
        return JsonResponse({"error": "File not found", "status": "error"}, status=404)

    if not owner_can_access_file(request, stored_file, api_key):
        return JsonResponse({"error": "You don't have permission to update this file", "status": "error"}, status=403)

    payload = get_request_payload(request)
    if payload is None or not hasattr(payload, 'get'):
        return JsonResponse({"error": "Invalid JSON body", "status": "error"}, status=400)

    is_public = coerce_bool(payload.get("is_public"))
    from core.features import enabled, disabled_response
    if is_public and not enabled('public_sharing', context=request):
        return disabled_response('public_sharing')
    try:
        public_expires_at = parse_public_expiry(payload) if is_public else None
    except (ValueError, OverflowError) as exc:
        return JsonResponse({"error": str(exc), "status": "error"}, status=400)

    with transaction.atomic():
        try:
            stored_file = StoredFile.objects.select_for_update().get(pk=stored_file.pk)
        except StoredFile.DoesNotExist:
            return JsonResponse({"error": "File not found", "status": "error"}, status=404)
        if stored_file.is_public and (not is_public or stored_file.public_expires_at != public_expires_at):
            # Links already handed out must stay dead, even if the owner later
            # shares again with the same expiry (INV-SHR-001).
            stored_file.share_version = F('share_version') + 1
        stored_file.is_public = is_public
        stored_file.public_expires_at = public_expires_at
        stored_file.save(update_fields=["is_public", "public_expires_at", "share_version"])
        stored_file.refresh_from_db(fields=["share_version"])

    return JsonResponse({
        "status": "success",
        "file_id": stored_file.file_id,
        **build_share_payload(stored_file, request),
    })

@login_required
@require_http_methods(["DELETE"])
def delete_file(request, file_id):
    from files.recovery_views import delete_owned_file
    return delete_owned_file(request, file_id)


@csrf_exempt
@require_http_methods(["DELETE"])
def delete_file_api(request, file_id):
    from files.recovery_views import delete_owned_file
    return delete_owned_file(request, file_id)


@csrf_exempt
@require_http_methods(["POST"])
def backup_dining_rooms(request):
    from files.recovery_views import trigger_backup
    return trigger_backup(request)


@csrf_exempt
@require_http_methods(["GET"])
def check_upload_status(request, task_id):
    """Check the status of a background upload task."""
    try:
        upload_job = UploadJob.objects.select_related('user', 'api_key', 'stored_file').get(task_id=task_id)
    except UploadJob.DoesNotExist:
        return JsonResponse({"error": "Upload job not found", "status": "error"}, status=404)

    api_key = get_api_key_from_request(request)
    allowed_by_api_key = api_key and upload_job.api_key_id == api_key.id
    allowed_by_session = request.user.is_authenticated and upload_job.user_id == request.user.id

    if not (allowed_by_api_key or allowed_by_session):
        return JsonResponse({"error": "You don't have permission to access this upload", "status": "error"}, status=403)

    response_data = {
        "task_id": task_id,
        "upload_id": upload_job.id,
        "status": upload_job.status,
        "operation_id": str(upload_job.operation_id),
        "phase": upload_job.phase,
        "state_version": upload_job.state_version,
        "reason_code": upload_job.reason_code or None,
        "phase_started_at": upload_job.phase_started_at.isoformat() if upload_job.phase_started_at else None,
        "next_eligible_at": upload_job.next_eligible_at.isoformat() if upload_job.next_eligible_at else None,
        "requires_review": upload_job.phase == UploadJob.PHASE_REVIEW_REQUIRED,
        "retry_allowed": upload_job.phase == UploadJob.PHASE_FAILED and upload_job.reason_code not in {
            'provider_outcome_unknown', 'worker_lease_expired',
        },
        "next_poll_after_seconds": 10 if upload_job.phase == UploadJob.PHASE_RECONCILING else 5,
    }

    if upload_job.stored_file and upload_job.stored_file.deleted_at:
        return JsonResponse({'status': 'deleted', 'upload_id': upload_job.pk}, status=410)
    if upload_job.status == UploadJob.STATUS_SUCCESS and upload_job.stored_file:
        response_data["is_stuck"] = False
        stored_file = upload_job.stored_file
        response_data.update({
            "original_filename": stored_file.original_filename,
            "mime_type": stored_file.mime_type,
            "size_bytes": stored_file.size_bytes,
            "created_at": stored_file.created_at.isoformat(),
            "api_key_masked": mask_api_key_obj(stored_file.api_key),
            "api_key_name": stored_file.api_key.name if stored_file.api_key else None,
            **build_file_payload(stored_file, request),
        })
    elif upload_job.status == UploadJob.STATUS_FAILED:
        stuck_reason, stuck_detail = get_upload_stuck_reason(upload_job)
        response_data["is_stuck"] = stuck_reason is not None
        if stuck_reason:
            response_data["stuck_reason"] = stuck_reason
            response_data["stuck_detail"] = stuck_detail
            response_data["message"] = "Upload failed and may require retry."
        response_data["error"] = upload_job.error_message or "Upload failed"
    else:
        # Durable job state is authoritative; diagnostics must never block polling.
        stuck_reason, stuck_detail = get_upload_stuck_reason(upload_job)
        response_data["is_stuck"] = stuck_reason is not None
        if stuck_reason:
            response_data["stuck_reason"] = stuck_reason
            response_data["stuck_detail"] = stuck_detail
            response_data["message"] = "Upload is taking longer than expected; completion is not yet confirmed."

    return JsonResponse(response_data)


@require_http_methods(["GET"])
def check_upload_request_status(request, request_id):
    api_key = get_api_key_from_request(request)
    if api_key is None:
        return JsonResponse({'error': 'Invalid or missing API key.'}, status=401)
    job = UploadJob.objects.filter(api_key=api_key, idempotency_key=f'api:{request_id}').first()
    if job is None:
        return JsonResponse({'error': 'Upload job not found.'}, status=404)
    response = check_upload_status(request, job.task_id)
    response['Cache-Control'] = 'private, no-store'
    return response


@require_http_methods(["GET"])
def check_upload_job_status(request, upload_id):
    """Canonical status lookup; task-id status remains the compatibility endpoint."""
    try:
        upload_job = UploadJob.objects.get(pk=upload_id)
    except UploadJob.DoesNotExist:
        return JsonResponse({"error": "Upload job not found", "status": "error"}, status=404)
    return check_upload_status(request, upload_job.task_id)


@csrf_exempt
@require_http_methods(["POST"])
def retry_upload(request, upload_id):
    """Retry a staged upload job without requiring the client to resend bytes."""
    try:
        upload_job = UploadJob.objects.select_related('user', 'api_key', 'stored_file').get(id=upload_id)
    except UploadJob.DoesNotExist:
        return JsonResponse({"error": "Upload job not found", "status": "error"}, status=404)

    api_key = get_api_key_from_request(request)
    if not api_key and csrf_check_failed(request):
        return JsonResponse({"error": "CSRF verification failed", "status": "error"}, status=403)

    allowed_by_api_key = api_key and upload_job.api_key_id == api_key.id
    allowed_by_session = request.user.is_authenticated and upload_job.user_id == request.user.id

    if not (allowed_by_api_key or allowed_by_session):
        return JsonResponse({"error": "You don't have permission to retry this upload", "status": "error"}, status=403)

    try:
        task = retry_upload_job(upload_job)
    except FileNotFoundError as exc:
        mark_upload_job_failed(upload_job, str(exc))
        return JsonResponse({
            "error": str(exc),
            "status": "failed",
            "upload_id": upload_job.id,
            "stuck_reason": STUCK_REASON_STAGED_FILE_MISSING,
        }, status=409)
    except ValueError as exc:
        return JsonResponse({"error": str(exc), "status": "error"}, status=409)
    except StagingError:
        return JsonResponse({'error': 'Unable to verify retained upload content.', 'status': 'error'}, status=503)

    return pending_upload_response(upload_job, task, "Upload retry queued")
