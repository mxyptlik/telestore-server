"""Durable file recovery operations; Telegram calls never hold database transactions."""
import asyncio
import uuid
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from core.features import enabled
from core.models import StoredFile, FileReplica, RecoveryEvent, BackupDestination, BackupRun
from core.telegram_utils import (
    get_user_client, disconnect_client, forward_message_via_user_client,
    delete_message_via_user_client,
)


# A delete request that timed out may still be carried out by Telegram. After this
# long it no longer can be, and looking at the message again gives the real answer.
PURGE_SETTLE = timedelta(minutes=10)


class RecoveryConflict(ValueError):
    pass


def is_split(file):
    """Files stored in several parts use files/parts/lifecycle.py (Stage 2)."""
    return (file.part_count or 1) > 1


def _split_conflicts():
    from files.parts.lifecycle import PartLifecycleConflict
    return PartLifecycleConflict


def ensure_unshared(channel_id, message_id, file):
    """INV-PRT-004: never delete a message another file, part or replica still uses."""
    from files.parts.pipeline import message_references
    if message_references(channel_id, message_id, excluding_file=file.pk):
        raise RecoveryConflict('Another file still references this Telegram message; nothing was deleted.')


def event(file, action, actor=None, run=None, **detail):
    return RecoveryEvent.objects.create(file=file, action=action, actor_id_value=actor,
                                        run=run, detail=detail)


@contextmanager
def exclusive(file_pk):
    token = str(uuid.uuid4())
    if not StoredFile.all_objects.filter(pk=file_pk, operation_token='').update(
            operation_token=token, operation_started_at=timezone.now()):
        raise RecoveryConflict('A recovery operation owns this file; inspect its audit trail before retrying.')
    try:
        yield StoredFile.all_objects.select_related('channel').get(pk=file_pk)
    finally:
        StoredFile.all_objects.filter(pk=file_pk, operation_token=token).update(
            operation_token='', operation_started_at=None)


def withdraw_share(file):
    """INV-SHR-001: make the file private and end every link issued so far.

    The version is raised in the database: share requests do not take the
    recovery lock, and writing "the version read earlier + 1" could move it
    backwards and revive a revoked link (S-2). Refresh the field after saving.
    """
    file.is_public = False
    file.public_expires_at = None
    file.share_version = F('share_version') + 1


def soft_delete(file_pk, actor=None):
    with exclusive(file_pk) as file, transaction.atomic():
        if file.deleted_at:
            return file
        file.deleted_at = timezone.now()
        file.recoverable_until = file.deleted_at + timedelta(days=settings.BACKUP_RECOVERY_DAYS)
        withdraw_share(file)
        file.save(update_fields=['deleted_at', 'recoverable_until', 'is_public',
                                 'public_expires_at', 'share_version'])
        file.refresh_from_db(fields=['share_version'])
        event(file, 'soft_deleted', actor, deadline=file.recoverable_until.isoformat())
        return file


async def _inspect(chat_id, message_id):
    client = await get_user_client()
    try:
        entity = await client.get_entity(int(chat_id))
        message = await client.get_messages(entity, ids=int(message_id))
        if not message or not message.media:
            return None
        document = getattr(message, 'document', None)
        size = getattr(getattr(message, 'file', None), 'size', None)
        return {'size': size, 'document_id': getattr(document, 'id', None)}
    finally:
        await disconnect_client(client)


def inspect_copy(channel, message_id):
    if not message_id:
        return None
    return asyncio.run(_inspect(channel.chat_id, message_id))


def verified(channel, message_id, file):
    if is_split(file):
        raise RecoveryConflict('This file is stored in parts; verify its parts instead.')
    is_primary = channel.pk == file.channel_id and message_id == file.message_id
    if not file.telegram_document_id and not is_primary:
        verified(file.channel, file.message_id, file)
        if not file.telegram_document_id:
            raise RecoveryConflict('Original document identity needs operator reconciliation.')
    info = inspect_copy(channel, message_id)
    if not info or info['size'] != file.size_bytes:
        raise RecoveryConflict('Copy is missing or its size does not match the file record.')
    identity = str(info['document_id']) if info['document_id'] is not None else ''
    if file.telegram_document_id and identity != file.telegram_document_id:
        raise RecoveryConflict('Copy document identity does not match the original.')
    if not file.telegram_document_id and identity and channel.pk == file.channel_id and message_id == file.message_id:
        file.telegram_document_id = identity
        StoredFile.all_objects.filter(pk=file.pk).update(telegram_document_id=identity)
    return info


def source_for(file, exclude_channel=None):
    locations = [(file.channel, file.message_id, None)]
    locations += [(r.channel, r.message_id, r) for r in file.replicas.select_related('channel')
                  .filter(status='verified', suppressed=False)]
    for channel, message_id, replica in locations:
        if channel.pk == exclude_channel:
            continue
        try:
            info = verified(channel, message_id, file)
            return channel, message_id, replica, info
        except Exception:
            continue
    raise RecoveryConflict('No accessible verified source copy; no content was discarded.')


def copy_to(file, channel, run=None):
    replica, _ = FileReplica.objects.get_or_create(file=file, channel=channel)
    if replica.suppressed:
        return 'skipped'
    if replica.message_id:
        info = inspect_copy(channel, replica.message_id)
        if info is not None:
            verified(channel, replica.message_id, file)
            replica.status = 'verified'
            replica.verified_at = timezone.now()
            replica.error = ''
            replica.save()
            return 'skipped'
        with transaction.atomic():
            event(file, 'replica_missing', run=run, replica_id=replica.pk, message_id=replica.message_id)
            if file.backup_channel_id == channel.pk and file.backup_message_id == replica.message_id:
                file.backup_message_id = None
                file.backup_file_id = None
                file.is_backed_up = False
                file.legacy_backup_unresolved = False
                file.save(update_fields=['backup_message_id', 'backup_file_id', 'is_backed_up', 'legacy_backup_unresolved'])
            replica.message_id = None
            replica.status = 'pending'
            replica.save(update_fields=['message_id', 'status'])
    if replica.status in ('copying', 'uncertain'):
        raise RecoveryConflict('Copy outcome is uncertain; reconcile before sending again.')
    source_channel, source_message, source, source_info = source_for(file, channel.pk)
    replica.source = source
    replica.generation = source.generation + 1 if source else 1
    replica.status = 'copying'
    replica.save()
    event(file, 'copy_started', run=run, replica_id=replica.pk)
    try:
        message_id = int(forward_message_via_user_client(source_message, source_channel.chat_id, channel.chat_id))
        replica.message_id = message_id
        replica.status = 'unverified'
        replica.save(update_fields=['message_id', 'status'])
        info = verified(channel, message_id, file)
        if source_info['document_id'] is not None and info['document_id'] != source_info['document_id']:
            raise RecoveryConflict('Forwarded document identity differs from its source.')
        replica.status = 'verified'
        replica.verified_at = timezone.now()
        replica.error = ''
        replica.save()
        event(file, 'copy_verified', run=run, replica_id=replica.pk)
        return 'success'
    except Exception:
        replica.status = 'unverified' if replica.message_id else 'uncertain'
        replica.error = 'Verification failed or provider outcome unknown; inspect before retrying.'
        replica.save(update_fields=['message_id', 'status', 'error'])
        event(file, 'copy_failed', run=run, replica_id=replica.pk, status=replica.status)
        raise


def backup_file(file_pk, run):
    with exclusive(file_pk) as file:
        if file.deleted_at:
            return 'skipped'
        rooms = file.uploader.dining_rooms.values_list('dining_room_id', flat=True)
        destinations = list(BackupDestination.objects.filter(room_id__in=rooms, enabled=True,
                            channel__is_active=True, channel__is_banned=False)
                            .exclude(channel_id=file.channel_id).select_related('channel').order_by('pk'))
        seen = set()
        for dest in destinations:
            if dest.channel_id in seen:
                continue
            seen.add(dest.channel_id)
            # Suppressed destinations remain intentional policy exceptions.
            if is_split(file):
                try:
                    from files.parts.lifecycle import copy_parts_to
                    copy_parts_to(file, dest.channel, run)
                except _split_conflicts() as exc:
                    raise RecoveryConflict(str(exc)) from exc
            else:
                copy_to(file, dest.channel, run)
            if len(seen) >= settings.BACKUP_REPLICA_TARGET:
                break
        if len(seen) < settings.BACKUP_REPLICA_TARGET:
            raise RecoveryConflict('Insufficient configured backup destinations.')
        return 'success'


def execute_run(run_id):
    if not enabled('backup_jobs'):
        BackupRun.objects.filter(pk=run_id, status='pending').update(status='disabled')
        return
    if not BackupRun.objects.filter(pk=run_id, status='pending').update(status='processing'):
        return
    run = BackupRun.objects.get(pk=run_id)
    try:
        files = StoredFile.objects.filter(created_at__lte=run.cutoff)
        for key, value in run.scope.items():
            lookup = {'room_id': 'uploader__dining_rooms__dining_room_id',
                      'user_id': 'uploader_id', 'channel_id': 'channel_id', 'file_id': 'file_id'}[key]
            files = files.filter(**{lookup: value})
        ids = files.distinct().values_list('pk', flat=True)
        for file_pk in ids.iterator(chunk_size=settings.BACKUP_BATCH_SIZE):
            if not enabled('backup_jobs'):
                raise RecoveryConflict('Backup jobs disabled during run.')
            try:
                result = backup_file(file_pk, run)
                event(StoredFile.all_objects.get(pk=file_pk), 'backup_file_result', run=run, result=result)
                if result == 'skipped':
                    run.skipped += 1
                else:
                    run.succeeded += 1
            except Exception as exc:
                run.failed += 1
                file = StoredFile.all_objects.get(pk=file_pk)
                event(file, 'backup_file_failed', run=run, error_type=type(exc).__name__,
                      reason=str(exc) if isinstance(exc, RecoveryConflict) else 'Provider or database operation failed.')
            run.save(update_fields=['succeeded', 'failed', 'skipped'])
        run.status = 'partial' if run.failed else 'success'
    except Exception:
        run.status = 'failed'
        run.error = 'Run interrupted; inspect audit records before starting a new run.'
    run.finished_at = timezone.now()
    run.save()


def restore(file_pk, actor, destination=None):
    if not enabled('file_restore'):
        raise RecoveryConflict('Restoration is disabled.')
    from core.access import has_permission
    can_restore_any = has_permission(actor, 'files.restore_any')
    with exclusive(file_pk) as file:
        if file.uploader_id != actor.pk and not can_restore_any:
            raise PermissionError('Not the file owner.')
        if not file.deleted_at and not can_restore_any:
            return file
        if file.purged_at:
            raise RecoveryConflict('All retained content has been purged.')
        if file.deleted_at and timezone.now() >= file.recoverable_until and not can_restore_any:
            raise PermissionError('Recovery window expired; administrator restoration is required.')
        if destination is not None and not can_restore_any:
            raise PermissionError('Only administrators may choose a destination.')
        changed_channel = destination is not None and destination.pk != file.channel_id
        if is_split(file):
            if changed_channel:
                raise RecoveryConflict('Moving a file stored in parts to another channel is not supported yet.')
            try:
                from files.parts.lifecycle import restore_parts
                restore_parts(file)
            except _split_conflicts() as exc:
                raise RecoveryConflict(str(exc)) from exc
            with transaction.atomic():
                file.deleted_at = None
                file.recoverable_until = None
                withdraw_share(file)
                file.save()
                file.refresh_from_db(fields=['share_version'])
                event(file, 'restored', actor.pk)
            return file
        refuse_while_purge_undecided(file)
        # Only confirmed absence permits same-channel replacement. A timeout is not absence.
        primary_info = None if changed_channel else inspect_copy(file.channel, file.message_id)
        if not changed_channel and primary_info is not None:
            verified(file.channel, file.message_id, file)
        else:
            # Keep the public file id stable while materializing a replacement primary.
            target = destination or file.channel
            if not target.is_active or target.is_banned:
                raise RecoveryConflict('Select an active destination channel.')
            copy_to(file, target)
            primary = file.replicas.get(channel=target, status='verified')
            if target.pk != file.channel_id:
                # Preserve the old primary location for future audit/purge.
                previous, _ = FileReplica.objects.get_or_create(file=file, channel=file.channel,
                    defaults={'message_id': file.message_id, 'status': 'unverified'})
                if previous.message_id != file.message_id:
                    raise RecoveryConflict('Old primary location conflicts with a tracked replica; reconcile first.')
            file.channel = target
            file.message_id = primary.message_id
            file.bot = None
            file.is_large_file = True
        with transaction.atomic():
            file.deleted_at = None
            file.recoverable_until = None
            withdraw_share(file)
            file.save()
            file.refresh_from_db(fields=['share_version'])
            event(file, 'restored', actor.pk)
        return file


def refuse_while_purge_undecided(file):
    """INV-DEL-001 (D-2): a purge that stopped halfway may have a delete still on its
    way; restoring now would let it destroy a live file. Files stored in parts are
    marked purged before anything is deleted, so they never get here half-purged."""
    if RecoveryEvent.objects.filter(file=file, action__in=('purge_started', 'purge_interrupted'),
                                    created_at__gt=timezone.now() - PURGE_SETTLE).exists():
        raise RecoveryConflict('A permanent delete of this file was interrupted moments ago and may still '
                               'take effect. Try again in 10 minutes.')


def remove_replica(file_pk, replica_pk, actor):
    if not enabled('replica_deletion'):
        raise RecoveryConflict('Replica deletion is disabled.')
    with exclusive(file_pk) as file:
        if file.uploader_id != actor.pk:
            raise PermissionError('Not the file owner.')
        replica = file.replicas.select_related('channel').get(pk=replica_pk)
        if replica.status in ('copying', 'uncertain'):
            raise RecoveryConflict('Reconcile uncertain copy before deletion.')
        if is_split(file):
            event(file, 'replica_delete_started', actor.pk, replica_id=replica.pk)
            try:
                from files.parts.lifecycle import remove_part_replicas
                remove_part_replicas(file, replica)
            except _split_conflicts() as exc:
                raise RecoveryConflict(str(exc)) from exc
            event(file, 'replica_deleted', actor.pk, replica_id=replica.pk)
            return
        if replica.channel_id == file.channel_id and replica.message_id == file.message_id:
            raise RecoveryConflict('Cannot remove the primary through the replica endpoint.')
        source_for(file, replica.channel_id)
        # Persist suppression before external deletion so future jobs never recreate it.
        replica.suppressed = True
        replica.status = 'deleting'
        replica.save()
        event(file, 'replica_delete_started', actor.pk, replica_id=replica.pk)
        if replica.message_id:
            ensure_unshared(replica.channel_id, replica.message_id, file)
            delete_message_via_user_client(replica.channel.chat_id, replica.message_id)
            if inspect_copy(replica.channel, replica.message_id):
                raise RecoveryConflict('Provider still returns the deleted replica.')
        replica.status = 'deleted'
        replica.save(update_fields=['status'])
        event(file, 'replica_deleted', actor.pk, replica_id=replica.pk)


def purge(file_pk, actor=None):
    if settings.BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY:
        raise RecoveryConflict('Retention policy preserves the final copy.')
    with exclusive(file_pk) as file:
        if not file.deleted_at or file.recoverable_until > timezone.now():
            raise RecoveryConflict('File is not eligible for purge.')
        if file.purged_at:
            return
        replicas = list(file.replicas.select_related('channel').exclude(status='deleted'))
        has_legacy = file.is_backed_up or file.backup_file_id or file.backup_message_id
        legacy_covered = (file.backup_channel_id and file.backup_message_id and
                          file.replicas.filter(channel_id=file.backup_channel_id,
                                               message_id=file.backup_message_id).exists())
        if file.legacy_backup_unresolved or (has_legacy and not legacy_covered):
            raise RecoveryConflict('Legacy backup location is untracked; reconcile before purge.')
        if any(r.status in ('copying', 'uncertain') for r in replicas):
            raise RecoveryConflict('Resolve uncertain copies before purging.')
        if is_split(file):
            event(file, 'purge_started', actor)
            try:
                from files.parts.lifecycle import purge_parts
                purge_parts(file)
            except _split_conflicts() as exc:
                raise RecoveryConflict(str(exc)) from exc
            event(file, 'purged', actor)
            return
        ensure_unshared(file.channel_id, file.message_id, file)
        for replica in replicas:
            if replica.message_id:
                ensure_unshared(replica.channel_id, replica.message_id, file)
        event(file, 'purge_started', actor)
        try:
            for replica in replicas:
                if replica.message_id:
                    delete_message_via_user_client(replica.channel.chat_id, replica.message_id)
                    if inspect_copy(replica.channel, replica.message_id):
                        raise RecoveryConflict('Replica deletion not confirmed.')
                replica.status = 'deleted'
                replica.save(update_fields=['status'])
                event(file, 'purge_replica_deleted', actor, replica_id=replica.pk)
            delete_message_via_user_client(file.channel.chat_id, file.message_id)
            if inspect_copy(file.channel, file.message_id):
                raise RecoveryConflict('Primary deletion not confirmed.')
        except Exception as exc:
            # The clock of refuse_while_purge_undecided() starts at the last request.
            event(file, 'purge_interrupted', actor, error_type=type(exc).__name__)
            raise
        file.purged_at = timezone.now()
        file.save(update_fields=['purged_at'])
        event(file, 'purged', actor)
