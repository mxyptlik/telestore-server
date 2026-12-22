"""Backup, restore, replica removal and purge for files stored in several parts.

core/recovery.py calls these for files with ``part_count > 1``; one-part files
keep the legacy single-message code. Every Telegram deletion goes through the
PartOrphan queue and the reference check in pipeline.delete_orphan
(INV-PRT-004). Callers hold ``core.recovery.exclusive(file)``.
"""
from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from core.models import FileReplica, PartReplica, StoredFilePart

from . import pipeline
from .transport import get_transport


class PartLifecycleConflict(ValueError):
    pass


def _parts(file):
    return list(StoredFilePart.objects.filter(file=file).select_related('channel').order_by('index'))


def _verified(transport, chat_id, message_id, part):
    """The copy exists and has the part's size (and identity, when known)."""
    info = transport.inspect(chat_id, message_id)
    if not info or info.get('size') != part.size:
        return False
    identity = str(info.get('document_id') or '')
    return not (part.telegram_document_id and identity and identity != part.telegram_document_id)


def copy_parts_to(file, channel, run=None, transport=None):
    """Make (or confirm) a verified copy of every part in ``channel``."""
    from core.recovery import event
    transport = transport or get_transport()
    umbrella, _ = FileReplica.objects.get_or_create(file=file, channel=channel)
    if umbrella.suppressed:
        return 'skipped'
    copied = 0
    for part in _parts(file):
        replica, _ = PartReplica.objects.get_or_create(
            part=part, channel=channel, defaults={'file_replica': umbrella})
        if replica.message_id and replica.status == 'verified' and _verified(
                transport, channel.chat_id, replica.message_id, part):
            continue
        if replica.message_id:
            # A copy we recorded is gone or wrong: queue it, never delete in place.
            pipeline.queue_orphan(channel.pk, replica.message_id, 'replica_invalid')
        replica.status = 'copying'
        replica.message_id = None
        replica.save(update_fields=['status', 'message_id'])
        message_id = transport.forward(part.message_id, part.channel.chat_id, channel.chat_id)
        replica.message_id = message_id
        replica.status = 'unverified'
        replica.save(update_fields=['status', 'message_id'])
        if not _verified(transport, channel.chat_id, message_id, part):
            raise PartLifecycleConflict(f'Copy of part {part.index} could not be verified.')
        replica.status = 'verified'
        replica.verified_at = timezone.now()
        replica.save(update_fields=['status', 'verified_at'])
        copied += 1
    umbrella.status = 'verified'
    umbrella.verified_at = timezone.now()
    umbrella.error = ''
    umbrella.save(update_fields=['status', 'verified_at', 'error'])
    event(file, 'copy_verified', run=run, replica_id=umbrella.pk, parts_copied=copied)
    return 'success' if copied else 'skipped'


def restore_parts(file, transport=None):
    """Make sure every part has a live primary; re-copy a missing one from a verified replica.

    Only confirmed absence (inspect returns None) triggers a replacement; a
    provider error aborts the restore with nothing changed.
    """
    transport = transport or get_transport()
    for part in _parts(file):
        info = transport.inspect(part.channel.chat_id, part.message_id)
        if info is not None:
            if info.get('size') != part.size:
                raise PartLifecycleConflict(f'Part {part.index} primary does not match its record.')
            continue
        source = next((replica for replica in part.replicas.select_related('channel').filter(status='verified')
                       if _verified(transport, replica.channel.chat_id, replica.message_id, part)), None)
        if source is None:
            raise PartLifecycleConflict(f'Part {part.index} has no accessible verified copy.')
        message_id = transport.forward(source.message_id, source.channel.chat_id, part.channel.chat_id)
        if not _verified(transport, part.channel.chat_id, message_id, part):
            pipeline.queue_orphan(part.channel_id, message_id, 'restore_copy_invalid')
            raise PartLifecycleConflict(f'Restored copy of part {part.index} could not be verified.')
        StoredFilePart.objects.filter(pk=part.pk, message_id=part.message_id).update(
            message_id=message_id, updated_at=timezone.now())


def remove_part_replicas(file, umbrella, transport=None):
    """Remove one channel's copies of every part, keeping a verified primary for each."""
    transport = transport or get_transport()
    parts = _parts(file)
    for part in parts:
        if not _verified(transport, part.channel.chat_id, part.message_id, part):
            raise PartLifecycleConflict(f'Part {part.index} has no verified primary; keeping its replica.')
    with transaction.atomic():
        umbrella.suppressed = True
        umbrella.status = 'deleting'
        umbrella.save(update_fields=['suppressed', 'status'])
        replicas = list(PartReplica.objects.filter(file_replica=umbrella).exclude(status='deleted'))
        PartReplica.objects.filter(pk__in=[r.pk for r in replicas]).update(status='deleting')
        for replica in replicas:
            pipeline.queue_orphan(replica.channel_id, replica.message_id, 'replica_removed')
    _delete_now([(r.channel_id, r.message_id) for r in replicas], transport)
    PartReplica.objects.filter(file_replica=umbrella, status='deleting').update(status='deleted')
    umbrella.status = 'deleted'
    umbrella.save(update_fields=['status'])


def purge_parts(file, transport=None):
    """Mark the file purged and queue every part and part-replica message, atomically."""
    transport = transport or get_transport()
    parts = _parts(file)
    replicas = list(PartReplica.objects.filter(part__file=file).exclude(status='deleted'))
    if any(r.status in ('copying', 'uncertain') for r in replicas):
        raise PartLifecycleConflict('Resolve uncertain copies before purging.')
    locations = [(p.channel_id, p.message_id) for p in parts] + [(r.channel_id, r.message_id) for r in replicas]
    with transaction.atomic():
        for channel_id, message_id in locations:
            pipeline.queue_orphan(channel_id, message_id, 'file_purged')
        file.purged_at = timezone.now()
        file.save(update_fields=['purged_at'])
    _delete_now(locations, transport)


def _delete_now(locations, transport):
    """Try the guarded deletion right away; anything left is retried by the sweeper."""
    from core.models import PartOrphan
    for channel_id, message_id in locations:
        if not message_id:
            continue
        orphan = PartOrphan.objects.filter(channel_id=channel_id, message_id=message_id,
                                           resolved_at__isnull=True).first()
        if orphan is not None:
            pipeline.delete_orphan(orphan.pk, transport)
