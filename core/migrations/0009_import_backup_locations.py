from django.db import migrations


def import_locations(apps, schema_editor):
    alias = schema_editor.connection.alias
    Room = apps.get_model('core', 'DiningRoom')
    File = apps.get_model('core', 'StoredFile')
    Destination = apps.get_model('core', 'BackupDestination')
    Replica = apps.get_model('core', 'FileReplica')
    for room in Room.objects.using(alias).exclude(backup_channel_id=None).iterator():
        Destination.objects.using(alias).get_or_create(room_id=room.pk, channel_id=room.backup_channel_id)
    for file in File.objects.using(alias).exclude(backup_message_id=None).iterator():
        channel_id = file.backup_channel_id
        if not channel_id:
            # Only infer a legacy location when all matching rooms agree.
            locations = set(Room.objects.using(alias).filter(current_channel_id=file.channel_id)
                            .exclude(backup_channel_id=None).values_list('backup_channel_id', flat=True))
            channel_id = next(iter(locations)) if len(locations) == 1 else None
        if channel_id:
            Replica.objects.using(alias).get_or_create(file_id=file.pk, channel_id=channel_id,
                defaults={'message_id': file.backup_message_id, 'status': 'unverified'})


class Migration(migrations.Migration):
    dependencies = [('core', '0008_backuprun_alter_storedfile_options_and_more')]
    operations = [migrations.RunPython(import_locations, migrations.RunPython.noop)]
