from django.db import migrations


def register_missing_destinations(apps, schema_editor):
    alias = schema_editor.connection.alias
    Room = apps.get_model('core', 'DiningRoom')
    Destination = apps.get_model('core', 'BackupDestination')
    rooms = Room.objects.using(alias).exclude(backup_channel_id=None)
    for room in rooms.iterator():
        # Existing disabled rows and additional destinations are deliberate policy.
        Destination.objects.using(alias).get_or_create(
            room_id=room.pk, channel_id=room.backup_channel_id)


class Migration(migrations.Migration):
    dependencies = [('core', '0018_file_organisation')]
    operations = [migrations.RunPython(register_missing_destinations, migrations.RunPython.noop)]
