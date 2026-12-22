"""The split-upload pipeline (Stage 2): chunks -> parts -> Telegram -> ready file.

Every function here is one action of specs/upload/Parts.tla and uses the same
name in tests/files/test_parts_state_machine.py. Each is a compare-and-swap on
durable state, so any of them may run twice, concurrently, or be cut short by
a crash; the crashpoints below mark every commit boundary.

    receive (views)        chunks land in per-part staging files, only inside
                           the part window [base, base + W)
    complete_part          missing -> staged once every byte is on disk; the
                           part's sha256 is recorded
    fold_hash              folds part `hash_cursor` into the persisted
                           whole-file SHA-256, strictly in order
    claim_part             staged -> transferring with a fresh lease token
    send_part              Telegram upload, captioned with the part's token
    commit_part            transferring(token) -> stored; a worker that lost its
                           lease queues its message as an orphan instead
    release_part           transferring(token) -> staged after a confirmed
                           failure or FloodWait (nothing was published)
    expire_lease           an expired lease is cleared (token -> none)
    recover_part           transferring without a lease: a message found by
                           token and size confirms "stored"; otherwise staged
    drop_staging           staging bytes go once the part is stored AND hashed
    finalize               all parts stored and hashed, digest matches: the file
                           and its part links are created in one transaction
    fail_upload / cleanup_abandoned / delete_orphans   the end of the road

Deletion protocol (INV-PRT-004): messages are never deleted on the spot. They
are queued as PartOrphan rows; a deleter claims a row, then re-checks every
reference, then deletes. Recovery never adopts a message that has a queued,
claimed or deleted orphan row. Together these close the race between a
recovery that adopts a message and a deleter that removes it.
"""
from __future__ import annotations

import logging
import os
import shutil
import threading
import uuid
from dataclasses import dataclass
from datetime import timedelta

from django.db import connections, transaction
from django.db.models import F, Min, Q
from django.utils import timezone

from core.crashpoints import crashpoint, register
from core.models import (
    FileReplica, PartOrphan, PartReplica, ResumableUpload, StoredFile, StoredFilePart,
)
from files import parallel_chunks

from . import config
from .hashing import ResumableSha256, hash_file_into, sha256_file
from .layout import check_tiling, part_layout
from .transport import (
    PartFloodWait, PartOutcomeUnknown, PartSendFailed, PartTransferError, get_transport,
)

logger = logging.getLogger(__name__)

CRASHPOINTS = (
    'part_staged_before_commit', 'part_staged_after_commit',
    'hash_folded_before_commit', 'hash_folded_after_commit',
    'part_claimed_after_commit',
    'part_uploaded_before_commit', 'part_stored_after_commit',
    'part_released_before_commit',
    'part_lease_expired_after_commit',
    'part_recovered_before_commit',
    'part_staging_unlinked_before_commit',
    'file_finalize_before_commit', 'file_finalize_after_commit',
    'orphan_claimed_after_commit', 'orphan_deleted_before_commit',
)
register(*CRASHPOINTS)

ACTIVE = (ResumableUpload.STATUS_RECEIVING, ResumableUpload.STATUS_FINALIZING)
ENDED = (ResumableUpload.STATUS_EXPIRED, ResumableUpload.STATUS_FAILED)
Parts = StoredFilePart.objects
Receipts = ResumableUpload.objects


class StagingGone(Exception):
    """The part's staging bytes are no longer on disk."""


@dataclass(frozen=True)
class Claim:
    part_id: int
    token: uuid.UUID
    attempt: int


# ---------------------------------------------------------------------------
# Layout and staging files
# ---------------------------------------------------------------------------

def upload_part_count(upload) -> int:
    return len(part_layout(upload.expected_size_bytes, upload.part_size))


def part_path(upload, index) -> str:
    return os.path.join(upload.receipt_path, f'p{index:06d}')


def create_parts(upload):
    """Create one 'missing' row per part of a new split receipt."""
    Parts.bulk_create([
        StoredFilePart(upload=upload, index=span.index, offset=span.offset, size=span.size)
        for span in part_layout(upload.expected_size_bytes, upload.part_size)
    ])


def window_base(upload) -> int:
    """Lowest part whose staging bytes may still exist (INV-PRT-006)."""
    base = Parts.filter(upload=upload, staging_deleted=False).aggregate(base=Min('index'))['base']
    return upload_part_count(upload) if base is None else base


def window_end(upload, base=None) -> int:
    """First byte offset the server refuses right now."""
    base = window_base(upload) if base is None else base
    return min(upload.expected_size_bytes, (base + (upload.part_window or 1)) * upload.part_size)


def write_chunk(upload, start, data):
    """Write and fsync one chunk into the staging files of the parts it touches."""
    cursor = 0
    while cursor < len(data):
        position = start + cursor
        index = position // upload.part_size
        inside = position - index * upload.part_size
        piece = data[cursor:cursor + min(len(data) - cursor, upload.part_size - inside)]
        descriptor = os.open(part_path(upload, index), os.O_RDWR | os.O_CREAT | getattr(os, 'O_BINARY', 0), 0o600)
        try:
            os.lseek(descriptor, inside, os.SEEK_SET)
            view = memoryview(piece)
            while view:
                written = os.write(descriptor, view)
                view = view[written:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        cursor += len(piece)


def remove_staging_file(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


# ---------------------------------------------------------------------------
# Scheduling hooks (patched to no-ops by the state-machine test)
# ---------------------------------------------------------------------------

def schedule_pump(upload_id):
    def enqueue():
        try:
            from files.tasks import pump_split_upload_task
            pump_split_upload_task.delay(str(upload_id))
        except Exception:
            logger.warning('Split upload pump not queued upload=%s; the sweeper will continue it.', upload_id)
    transaction.on_commit(enqueue)


def schedule_transfer(part_id):
    def enqueue():
        try:
            from files.tasks import transfer_part_task
            transfer_part_task.delay(part_id)
        except Exception:
            logger.warning('Part transfer not queued part=%s; the sweeper will continue it.', part_id)
    transaction.on_commit(enqueue)


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def complete_part(part_id) -> bool:
    """CompletePart: missing -> staged once all of the part's bytes are durable."""
    part = Parts.select_related('upload').filter(pk=part_id).first()
    if part is None or part.state != StoredFilePart.STATE_MISSING or part.upload is None:
        return False
    upload = part.upload
    if upload.status not in ACTIVE:
        return False
    if not parallel_chunks.covers(upload.received_ranges, part.offset, part.offset + part.size):
        return False
    digest = sha256_file(part_path(upload, part.index), expected_size=part.size)
    crashpoint('part_staged_before_commit')
    updated = Parts.filter(pk=part.pk, state=StoredFilePart.STATE_MISSING).update(
        state=StoredFilePart.STATE_STAGED, sha256=digest, next_eligible_at=None, updated_at=timezone.now())
    crashpoint('part_staged_after_commit')
    return bool(updated)


def fold_hash(upload_id) -> int:
    """FoldHash: advance the whole-file SHA-256 over every consecutive staged part."""
    folded = 0
    while True:
        upload = Receipts.filter(pk=upload_id).first()
        if upload is None or upload.status not in ACTIVE:
            return folded
        index = upload.hash_cursor
        if index >= upload_part_count(upload):
            return folded
        part = Parts.filter(upload=upload, index=index).first()
        if part is None or part.state == StoredFilePart.STATE_MISSING or part.staging_deleted:
            return folded
        try:
            state, own = hash_file_into(upload.hash_state or None, part_path(upload, index), expected_size=part.size)
        except (OSError, ValueError):
            fail_upload(upload.pk, 'staging_corrupted')
            return folded
        if own != part.sha256:
            # The staged bytes changed after they were verified: never store them.
            fail_upload(upload.pk, 'staging_corrupted')
            return folded
        crashpoint('hash_folded_before_commit')
        advanced = Receipts.filter(pk=upload.pk, hash_cursor=index, status__in=ACTIVE).update(
            hash_cursor=index + 1, hash_state=state)
        crashpoint('hash_folded_after_commit')
        folded += advanced


def claim_part(part_id, *, now=None):
    """ClaimPart: staged -> transferring under a new lease, if eligible."""
    now = now or timezone.now()
    token = uuid.uuid4()
    eligible = (Parts.filter(pk=part_id, state=StoredFilePart.STATE_STAGED, upload__status__in=ACTIVE,
                             attempts__lt=config.max_attempts())
                .filter(Q(next_eligible_at__isnull=True) | Q(next_eligible_at__lte=now)))
    if not Parts.filter(pk__in=eligible.values('pk')).update(
            state=StoredFilePart.STATE_TRANSFERRING, lease_token=token,
            lease_expires_at=now + timedelta(seconds=config.lease_seconds()),
            attempts=F('attempts') + 1, updated_at=now):
        return None
    crashpoint('part_claimed_after_commit')
    part = Parts.get(pk=part_id)
    return Claim(part_id, token, part.attempts)


def _renew_lease(claim, stopped):
    interval = max(1, config.lease_seconds() // 3)
    try:
        while not stopped.wait(interval):
            Parts.filter(pk=claim.part_id, lease_token=claim.token,
                         state=StoredFilePart.STATE_TRANSFERRING).update(
                lease_expires_at=timezone.now() + timedelta(seconds=config.lease_seconds()))
    finally:
        connections.close_all()


def send_part(claim, transport=None):
    """TelegramUpload: publish the staged bytes; raises PartTransferError subclasses."""
    transport = transport or get_transport()
    part = Parts.select_related('upload__channel').get(pk=claim.part_id)
    upload = part.upload
    path = part_path(upload, part.index)
    if part.staging_deleted or not os.path.isfile(path):
        raise StagingGone(path)
    filename = f'{upload.original_filename}.part{part.index + 1:04d}'
    stopped = threading.Event()
    renewer = None
    if not getattr(transport, 'synchronous', False):
        renewer = threading.Thread(target=_renew_lease, args=(claim, stopped), daemon=True,
                                   name=f'part-lease-{claim.part_id}')
        renewer.start()
    try:
        return transport.upload(path, filename, upload.channel.chat_id, part.operation_token)
    finally:
        stopped.set()
        if renewer is not None:
            renewer.join(timeout=1)


def queue_orphan(channel_id, message_id, reason, part=None):
    """Queue a message for guarded deletion (never deletes on the spot)."""
    if not channel_id or not message_id:
        return None
    orphan, created = PartOrphan.objects.get_or_create(
        channel_id=channel_id, message_id=message_id,
        defaults={'reason': reason, 'part_id': getattr(part, 'pk', part)})
    if not created and orphan.resolution == 'referenced':
        PartOrphan.objects.filter(pk=orphan.pk, resolution='referenced').update(
            resolution='', resolved_at=None, reason=reason)
    return orphan


def commit_part(claim, sent) -> bool:
    """CommitPart: record the confirmed message, only while still holding the lease."""
    part = Parts.select_related('upload').get(pk=claim.part_id)
    channel_id = part.upload.channel_id
    crashpoint('part_uploaded_before_commit')
    now = timezone.now()
    if sent.size != part.size:
        queue_orphan(channel_id, sent.message_id, 'size_mismatch', part)
        release_part(claim, delay=config.retry_delay(claim.attempt), error='telegram_size_mismatch')
        return False
    stored = Parts.filter(pk=part.pk, state=StoredFilePart.STATE_TRANSFERRING, lease_token=claim.token).update(
        state=StoredFilePart.STATE_STORED, channel_id=channel_id, message_id=sent.message_id,
        telegram_file_id=sent.file_id, telegram_document_id=sent.document_id,
        lease_token=None, lease_expires_at=None, stored_at=now, last_error='', next_eligible_at=None,
        updated_at=now)
    if not stored:
        current = Parts.get(pk=part.pk)
        if current.message_id != sent.message_id:
            queue_orphan(channel_id, sent.message_id, 'lease_lost', part)
        return False
    Receipts.filter(pk=part.upload_id, status=ResumableUpload.STATUS_RECEIVING).update(
        expires_at=now + timedelta(seconds=_ttl()))
    crashpoint('part_stored_after_commit')
    return True


def release_part(claim, *, delay, error) -> bool:
    """Release: a confirmed failure or FloodWait returns the part to staged."""
    crashpoint('part_released_before_commit')
    now = timezone.now()
    return bool(Parts.filter(pk=claim.part_id, state=StoredFilePart.STATE_TRANSFERRING,
                             lease_token=claim.token).update(
        state=StoredFilePart.STATE_STAGED, lease_token=None, lease_expires_at=None,
        next_eligible_at=now + timedelta(seconds=max(0, delay)), last_error=error[:100], updated_at=now))


def transfer_part(part_id, transport=None) -> str:
    """Claim, upload and commit one part (the body of the Celery task)."""
    claim = claim_part(part_id)
    if claim is None:
        return 'not_claimed'
    try:
        sent = send_part(claim, transport)
    except PartFloodWait as exc:
        release_part(claim, delay=max(1, exc.seconds), error=exc.code)
        return 'flood_wait'
    except PartSendFailed as exc:
        release_part(claim, delay=config.retry_delay(claim.attempt), error=exc.code)
        return 'failed'
    except PartOutcomeUnknown:
        # The message may exist: keep the lease until it expires, then recovery
        # looks for the message before anything is sent again.
        Parts.filter(pk=part_id, lease_token=claim.token).update(last_error='telegram_outcome_unknown')
        return 'unknown'
    except StagingGone:
        return 'staging_gone'
    committed = commit_part(claim, sent)
    return 'stored' if committed else 'lease_lost'


def expire_lease(part_id, *, now=None) -> bool:
    """ExpireLease: clear the lease of a transfer whose lease time has passed."""
    now = now or timezone.now()
    cleared = Parts.filter(pk=part_id, state=StoredFilePart.STATE_TRANSFERRING, lease_token__isnull=False,
                           lease_expires_at__lte=now).update(lease_token=None, updated_at=now)
    if cleared:
        crashpoint('part_lease_expired_after_commit')
    return bool(cleared)


def _orphan_blocked(channel_id, message_id):
    return PartOrphan.objects.filter(channel_id=channel_id, message_id=message_id).exclude(resolution='referenced')


def recover_part(part_id, transport=None) -> str:
    """RecoverPart: confirm a lost outcome by the part's token, or send it back to staged."""
    part = Parts.select_related('upload__channel').filter(pk=part_id).first()
    if part is None or part.state != StoredFilePart.STATE_TRANSFERRING or part.lease_token is not None:
        return 'skipped'
    upload = part.upload
    transport = transport or get_transport()
    try:
        found = transport.find(upload.channel.chat_id, part.operation_token)
    except Exception:
        logger.warning('Part recovery lookup failed part=%s; will retry.', part_id)
        return 'lookup_failed'
    matching = sorted((item for item in found if item.size == part.size), key=lambda item: item.message_id)
    now = timezone.now()
    if upload.status not in ACTIVE:
        for item in found:
            queue_orphan(upload.channel_id, item.message_id, 'abandoned_upload', part)
        Parts.filter(pk=part.pk, state=StoredFilePart.STATE_TRANSFERRING, lease_token__isnull=True).update(
            state=StoredFilePart.STATE_STAGED, updated_at=now)
        return 'abandoned'
    for item in found:
        if item.size != part.size:
            queue_orphan(upload.channel_id, item.message_id, 'size_mismatch', part)
    crashpoint('part_recovered_before_commit')
    for item in matching:
        # The part row lock serialises adoption with a deleter's reference
        # check (delete_orphan locks the same row); the orphan query below
        # runs after the lock is held, so it sees any queued row.
        with transaction.atomic():
            locked = Parts.select_for_update().filter(
                pk=part.pk, state=StoredFilePart.STATE_TRANSFERRING, lease_token__isnull=True).exists()
            adopted = locked and not _orphan_blocked(upload.channel_id, item.message_id).exists() and bool(
                Parts.filter(pk=part.pk, state=StoredFilePart.STATE_TRANSFERRING, lease_token__isnull=True)
                .update(state=StoredFilePart.STATE_STORED, channel_id=upload.channel_id,
                        message_id=item.message_id, telegram_file_id=item.file_id,
                        telegram_document_id=item.document_id, stored_at=now, lease_expires_at=None,
                        last_error='', next_eligible_at=None, updated_at=now))
        if adopted:
            for other in matching:
                if other.message_id != item.message_id:
                    queue_orphan(upload.channel_id, other.message_id, 'duplicate_send', part)
            return 'stored'
        if Parts.filter(pk=part.pk).exclude(state=StoredFilePart.STATE_TRANSFERRING).exists():
            return 'skipped'
    Parts.filter(pk=part.pk, state=StoredFilePart.STATE_TRANSFERRING, lease_token__isnull=True).update(
        state=StoredFilePart.STATE_STAGED, lease_expires_at=None, next_eligible_at=None,
        last_error='telegram_outcome_unknown', updated_at=now)
    return 'staged'


def drop_staging(part_id) -> bool:
    """DropStaging: remove a part's staging bytes once it is stored and hashed."""
    part = Parts.select_related('upload').filter(pk=part_id).first()
    if (part is None or part.staging_deleted or part.state != StoredFilePart.STATE_STORED
            or part.upload is None or part.index >= part.upload.hash_cursor):
        return False
    remove_staging_file(part_path(part.upload, part.index))
    crashpoint('part_staging_unlinked_before_commit')
    return bool(Parts.filter(pk=part.pk, state=StoredFilePart.STATE_STORED, staging_deleted=False).update(
        staging_deleted=True, updated_at=timezone.now()))


def request_finalize(upload_id, client_digest='') -> bool:
    """RequestFinalize: the client has sent every byte; no client is needed after this."""
    now = timezone.now()
    changes = {'status': ResumableUpload.STATUS_FINALIZING, 'inflight_ranges': [], 'updated_at': now,
               'range_version': F('range_version') + 1}
    upload = Receipts.get(pk=upload_id)
    if client_digest and not upload.expected_sha256:
        changes['expected_sha256'] = client_digest
    if parallel_chunks.missing_ranges(upload.received_ranges, upload.expected_size_bytes):
        return False
    return bool(Receipts.filter(pk=upload_id, status=ResumableUpload.STATUS_RECEIVING).update(**changes))


def _ttl():
    from django.conf import settings
    return settings.UPLOAD_RESUMABLE_TTL_SECONDS


def finalize(upload_id, transport=None):
    """Finalize: every part stored and hashed and the digest matches -> the file is ready."""
    upload = Receipts.select_related('channel').filter(pk=upload_id).first()
    if upload is None or upload.status != ResumableUpload.STATUS_FINALIZING:
        return None
    count = upload_part_count(upload)
    parts = list(Parts.filter(upload=upload).order_by('index'))
    if (len(parts) != count or upload.hash_cursor != count
            or any(part.state != StoredFilePart.STATE_STORED for part in parts)):
        return None
    running = ResumableSha256.from_state(upload.hash_state)
    if running.bytes_hashed != upload.expected_size_bytes:
        fail_upload(upload.pk, 'hash_incomplete')
        return None
    digest = running.hexdigest()
    if upload.expected_sha256 and digest != upload.expected_sha256:
        fail_upload(upload.pk, 'checksum_mismatch')
        return None
    check_tiling(parts, upload.expected_size_bytes)
    first = parts[0]
    crashpoint('file_finalize_before_commit')
    with transaction.atomic():
        single = count == 1
        stored = StoredFile(
            file_id=first.telegram_file_id if single and first.telegram_file_id else f'tsp_{uuid.uuid4().hex}',
            # A one-part file is shaped exactly like a legacy large file. A
            # multi-part file has no single message: legacy single-message code
            # paths fail closed instead of acting on part 0 alone.
            message_id=first.message_id if single else None,
            original_filename=upload.original_filename, mime_type=upload.mime_type,
            size_bytes=upload.expected_size_bytes, uploader_id=upload.user_id, api_key_id=upload.api_key_id,
            bot=None, channel_id=upload.channel_id, is_large_file=True,
            telegram_document_id=first.telegram_document_id if single else '',
            part_count=count, part_size=upload.part_size, content_sha256=digest,
        )
        stored._split_parts = True
        stored.save()
        Parts.filter(upload=upload, file__isnull=True).update(file=stored)
        if not Receipts.filter(pk=upload.pk, status=ResumableUpload.STATUS_FINALIZING).update(
                status=ResumableUpload.STATUS_COMPLETED, result_file=stored,
                received_size_bytes=upload.expected_size_bytes, updated_at=timezone.now()):
            transaction.set_rollback(True)
            return None
    crashpoint('file_finalize_after_commit')
    queue_duplicates(upload, transport)
    try:
        from operations.events import record_file_completion
        record_file_completion(stored, source='sdk' if upload.api_key_id else 'web',
                               operation_id=f'split:{upload.pk}', original_bytes=upload.expected_size_bytes)
    except Exception:
        logger.exception('Upload completion metric not recorded upload=%s', upload.pk)
    _remove_staging_dir(upload)
    return stored


def fail_upload(upload_id, code) -> bool:
    """An unrecoverable upload (checksum mismatch, corrupted staging) ends as failed."""
    failed = Receipts.filter(pk=upload_id, status__in=ACTIVE).update(
        status=ResumableUpload.STATUS_FAILED, error_code=code[:64], inflight_ranges=[],
        range_version=F('range_version') + 1, updated_at=timezone.now())
    if failed:
        from core.alerts import record_operational_alert
        record_operational_alert(f'split_upload.{code}', severity='warning', dedupe_key=f'split_upload:{upload_id}')
    return bool(failed)


def _remove_staging_dir(upload):
    if upload.receipt_path and os.path.isdir(upload.receipt_path):
        shutil.rmtree(upload.receipt_path, ignore_errors=True)
    if upload.receipt_path and not os.path.exists(upload.receipt_path):
        Receipts.filter(pk=upload.pk, receipt_path=upload.receipt_path).update(receipt_path='')


def queue_duplicates(upload, transport=None) -> bool:
    """Queue extra copies of parts that were sent more than once.

    A timed-out send can publish a message after recovery already looked for
    it; the part is then sent again. Those duplicates carry the part's token,
    so one search per retried part finds them. An owner retry resets the attempt
    counter, so its receipt also marks a part as retried. Returns False if a
    lookup failed.
    """
    transport = transport or get_transport()
    complete = True
    retried = Q(attempts__gt=1) | Q(owner_commands__status='accepted')
    for part in Parts.filter(retried, upload=upload).exclude(state=StoredFilePart.STATE_TRANSFERRING).distinct():
        try:
            found = transport.find(upload.channel.chat_id, part.operation_token)
        except Exception:
            complete = False
            continue
        for item in found:
            if item.message_id != part.message_id:
                queue_orphan(upload.channel_id, item.message_id, 'duplicate_send', part)
    return complete


def cleanup_abandoned(upload_id, transport=None) -> bool:
    """CleanupAbandoned: an expired or failed upload frees its disk and queues its messages.

    Returns True once nothing of the upload remains to clean.
    """
    upload = Receipts.filter(pk=upload_id).first()
    if upload is None or upload.status not in ENDED:
        return False
    now = timezone.now()
    clean = True
    for part in Parts.filter(upload=upload, file__isnull=True):
        if part.state == StoredFilePart.STATE_TRANSFERRING:
            if part.lease_token is not None and not expire_lease(part.pk, now=now):
                clean = False  # a live worker still holds it; its commit will be cleaned next time
                continue
            if recover_part(part.pk, transport) == 'lookup_failed':
                clean = False
                continue
            part.refresh_from_db()
        if part.message_id:
            queue_orphan(part.channel_id, part.message_id, 'abandoned_upload', part)
        if not part.staging_deleted and upload.receipt_path:
            remove_staging_file(part_path(upload, part.index))
            Parts.filter(pk=part.pk).update(staging_deleted=True, updated_at=now)
    if clean:
        clean = queue_duplicates(upload, transport)
    if clean:
        _remove_staging_dir(upload)
    return clean


# ---------------------------------------------------------------------------
# References and deletion (INV-PRT-004)
# ---------------------------------------------------------------------------

def message_references(channel_id, message_id, *, excluding_file=None) -> list[str]:
    """Everything that still uses this Telegram message. Empty means deletable.

    ``excluding_file`` ignores the references held by one file (the file whose
    own purge or replica removal is asking).
    """
    found = []
    parts = Parts.filter(channel_id=channel_id, message_id=message_id)
    part_replicas = PartReplica.objects.filter(channel_id=channel_id, message_id=message_id)
    files = StoredFile.all_objects.filter(purged_at__isnull=True)
    replicas = FileReplica.objects.filter(channel_id=channel_id, message_id=message_id)
    if excluding_file is not None:
        parts = parts.exclude(file_id=excluding_file)
        part_replicas = part_replicas.exclude(part__file_id=excluding_file)
        files = files.exclude(pk=excluding_file)
        replicas = replicas.exclude(file_id=excluding_file)
    if parts.filter(Q(file__isnull=False, file__purged_at__isnull=True)
                    | Q(file__isnull=True, upload__status__in=ACTIVE)).exists():
        found.append('part')
    if part_replicas.exclude(status__in=('deleted', 'deleting')).filter(
            part__file__purged_at__isnull=True).exists():
        found.append('part_replica')
    if files.filter(channel_id=channel_id, message_id=message_id).exists():
        found.append('file')
    if files.filter(backup_channel_id=channel_id, backup_message_id=message_id).exists():
        found.append('legacy_backup')
    if replicas.exclude(status__in=('deleted', 'deleting')).filter(file__purged_at__isnull=True).exists():
        found.append('replica')
    return found


def claim_orphan(orphan_id, *, stale_after=600):
    """Claim a queued orphan for deletion (a stale claim may be taken over)."""
    now = timezone.now()
    claimed = PartOrphan.objects.filter(pk=orphan_id, resolved_at__isnull=True).filter(
        Q(resolution='') | Q(resolution='deleting', claimed_at__lte=now - timedelta(seconds=stale_after))
    ).update(resolution='deleting', claimed_at=now, attempts=F('attempts') + 1)
    if claimed:
        crashpoint('orphan_claimed_after_commit')
    return bool(claimed)


def delete_orphan(orphan_id, transport=None) -> str:
    """Claim, re-check references, delete, confirm. Returns the outcome."""
    if not claim_orphan(orphan_id):
        return 'not_claimed'
    orphan = PartOrphan.objects.select_related('channel').get(pk=orphan_id)
    with transaction.atomic():
        if orphan.part_id:
            # Serialise with recover_part adopting this message (same row lock).
            list(Parts.select_for_update().filter(pk=orphan.part_id).values_list('pk', flat=True))
        if message_references(orphan.channel_id, orphan.message_id):
            PartOrphan.objects.filter(pk=orphan.pk, resolution='deleting').update(
                resolution='referenced', resolved_at=timezone.now())
            return 'referenced'
    transport = transport or get_transport()
    try:
        transport.delete(orphan.channel.chat_id, orphan.message_id)
        still_there = transport.inspect(orphan.channel.chat_id, orphan.message_id)
    except Exception:
        PartOrphan.objects.filter(pk=orphan.pk, resolution='deleting').update(resolution='')
        return 'retry'
    if still_there is not None:
        PartOrphan.objects.filter(pk=orphan.pk, resolution='deleting').update(resolution='')
        return 'retry'
    crashpoint('orphan_deleted_before_commit')
    PartOrphan.objects.filter(pk=orphan.pk).update(resolution='deleted', resolved_at=timezone.now())
    return 'deleted'


def delete_orphans(transport=None, *, limit=50) -> dict:
    outcomes = {}
    for orphan_id in PartOrphan.objects.filter(resolved_at__isnull=True).order_by('created_at').values_list(
            'pk', flat=True)[:limit]:
        outcome = delete_orphan(orphan_id, transport)
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
    return outcomes


# ---------------------------------------------------------------------------
# The pump: run every enabled action of one upload once
# ---------------------------------------------------------------------------

def pump(upload_id, transport=None, *, dispatch=True) -> str:
    upload = Receipts.filter(pk=upload_id, chunk_mode=ResumableUpload.MODE_SPLIT).first()
    if upload is None:
        return 'missing'
    if upload.status == ResumableUpload.STATUS_COMPLETED:
        if upload.receipt_path:
            # Finalize committed but its worker died before cleaning up.
            if queue_duplicates(upload, transport):
                _remove_staging_dir(upload)
        return 'completed'
    if upload.status in ENDED:
        cleanup_abandoned(upload.pk, transport)
        return upload.status
    for part_id in Parts.filter(upload=upload, state=StoredFilePart.STATE_MISSING).values_list('pk', flat=True):
        complete_part(part_id)
    fold_hash(upload.pk)
    for part_id in Parts.filter(upload=upload, state=StoredFilePart.STATE_STORED,
                                staging_deleted=False).values_list('pk', flat=True):
        drop_staging(part_id)
    now = timezone.now()
    for part_id in Parts.filter(upload=upload, state=StoredFilePart.STATE_TRANSFERRING,
                                lease_token__isnull=False, lease_expires_at__lte=now).values_list('pk', flat=True):
        expire_lease(part_id, now=now)
    for part_id in Parts.filter(upload=upload, state=StoredFilePart.STATE_TRANSFERRING,
                                lease_token__isnull=True).values_list('pk', flat=True):
        recover_part(part_id, transport)
    if dispatch:
        eligible = (Parts.filter(upload=upload, state=StoredFilePart.STATE_STAGED,
                                 attempts__lt=config.max_attempts())
                    .filter(Q(next_eligible_at__isnull=True) | Q(next_eligible_at__lte=now)))
        for part_id in eligible.values_list('pk', flat=True):
            schedule_transfer(part_id)
    upload.refresh_from_db()
    if upload.status == ResumableUpload.STATUS_FINALIZING:
        if finalize(upload.pk, transport) is not None:
            return 'completed'
    upload.refresh_from_db()
    return upload.status


def parked_parts(upload):
    """Parts that used every automatic attempt: a clear, retryable failure (INV-PRT-009)."""
    return Parts.filter(upload=upload, state=StoredFilePart.STATE_STAGED, attempts__gte=config.max_attempts())


def retry_parked_part(part_id, *, expected_updated_at=None) -> bool:
    """Owner retry: give a parked part a fresh set of attempts.

    With ``expected_updated_at`` the reset applies only to the exact state the
    owner reviewed: every pipeline action moves ``updated_at``, so a part that
    recovered, or was retried and parked again, is left alone.
    """
    part = Parts.filter(pk=part_id).first()
    if part is None:
        return False
    parked = Parts.filter(pk=part_id, state=StoredFilePart.STATE_STAGED, upload__status__in=ACTIVE,
                          attempts__gte=config.max_attempts())
    if expected_updated_at is not None:
        parked = parked.filter(updated_at=expected_updated_at)
    updated = parked.update(
        attempts=0, next_eligible_at=None, last_error='', updated_at=timezone.now())
    if updated:
        schedule_pump(part.upload_id)
    return bool(updated)
