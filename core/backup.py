"""Compatibility entry points for the verified replica recovery service."""
from core.features import enabled
from core.models import BackupRun, StoredFile, BackupDestination
from core.recovery import backup_file, execute_run, RecoveryConflict
from core.telegram_utils import check_channel_availability


def perform_scheduled_backups():
    from core.tasks import schedule_replica_backup
    return schedule_replica_backup()


def ensure_room_backup_destination(dining_room):
    """Register a room's configured backup without changing existing policy."""
    if not dining_room.backup_channel_id:
        return None
    destination, _ = BackupDestination.objects.get_or_create(
        room=dining_room, channel_id=dining_room.backup_channel_id)
    return destination


def backup_dining_room_files(dining_room):
    if not enabled('backup_jobs'):
        return 'disabled'
    ensure_room_backup_destination(dining_room)
    run = BackupRun.objects.create(scope={'room_id': dining_room.pk})
    execute_run(run.pk)
    return str(run.pk)


def check_channel_status():
    if not enabled('channel_failover'):
        return 'disabled'
    from core.models import TelegramChannel
    return {channel.pk: check_channel_availability(channel.chat_id)
            for channel in TelegramChannel.objects.filter(is_active=True)}


def handle_banned_channel(banned_channel):
    raise RecoveryConflict('Use a scoped recovery dry run; channel promotion requires verified per-file recovery.')


def migrate_files_from_banned_channel(banned_channel, new_primary_channel, new_backup_channel):
    raise RecoveryConflict('Use recovery restore with an explicit destination; legacy bulk migration is retired.')
