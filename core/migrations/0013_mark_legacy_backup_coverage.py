from django.db import migrations
from django.db.models import Q


def mark_coverage(apps, schema_editor):
    File = apps.get_model('core', 'StoredFile')
    Replica = apps.get_model('core', 'FileReplica')
    alias = schema_editor.connection.alias
    files = File.objects.using(alias).filter(Q(is_backed_up=True) | Q(backup_message_id__isnull=False) |
                                            (Q(backup_file_id__isnull=False) & ~Q(backup_file_id='')))
    for file in files.iterator():
        locations = list(Replica.objects.using(alias).filter(file_id=file.pk,
                         message_id=file.backup_message_id).exclude(message_id=None))
        if not file.backup_channel_id and len(locations) == 1:
            file.backup_channel_id = locations[0].channel_id
        file.legacy_backup_unresolved = not any(r.channel_id == file.backup_channel_id for r in locations)
        file.save(using=alias, update_fields=['backup_channel', 'legacy_backup_unresolved'])


class Migration(migrations.Migration):
    dependencies = [('core', '0012_storedfile_legacy_backup_unresolved_and_more')]
    operations = [migrations.RunPython(mark_coverage, migrations.RunPython.noop)]
