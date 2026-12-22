"""Turn every existing file into a one-part file (Stage 2, INV-PRT-008).

Forward: each StoredFile (live, trashed and purged alike) gets part_count=1,
part_size=size_bytes and one StoredFilePart row copied from its own location
fields. Reading still uses the file's own fields for one-part files, so the
bytes served do not change.

Backward: removes those one-part rows. It refuses to run while any file is
stored in more than one part, because the old schema cannot describe such a
file and reversing would lose the location of its later parts.
"""
from django.db import migrations
from django.db.models import F

BATCH = 1000


def forward(apps, schema_editor):
    StoredFile = apps.get_model('core', 'StoredFile')
    StoredFilePart = apps.get_model('core', 'StoredFilePart')
    UploadJob = apps.get_model('core', 'UploadJob')
    files = StoredFile._base_manager.filter(parts__isnull=True).order_by('pk')
    batch = []
    last_pk = 0
    while True:
        rows = list(files.filter(pk__gt=last_pk).values(
            'pk', 'size_bytes', 'channel_id', 'message_id', 'file_id', 'telegram_document_id', 'created_at')[:BATCH])
        if not rows:
            break
        last_pk = rows[-1]['pk']
        digests = {}
        for file_pk, digest, size in UploadJob.objects.filter(
                stored_file_id__in=[row['pk'] for row in rows], status='success',
                staged_object__isnull=False).values_list(
                    'stored_file_id', 'staged_object__sha256', 'staged_object__actual_size_bytes'):
            digests.setdefault(file_pk, {})[size] = digest or ''
        for row in rows:
            batch.append(StoredFilePart(
                file_id=row['pk'], index=0, offset=0, size=max(0, row['size_bytes'] or 0),
                sha256=digests.get(row['pk'], {}).get(row['size_bytes'], ''),
                state='stored', channel_id=row['channel_id'], message_id=row['message_id'],
                telegram_file_id=row['file_id'] or '', telegram_document_id=row['telegram_document_id'] or '',
                staging_deleted=True, stored_at=row['created_at'],
            ))
        StoredFilePart.objects.bulk_create(batch)
        batch = []
        StoredFile._base_manager.filter(pk__in=[row['pk'] for row in rows]).update(
            part_count=1, part_size=F('size_bytes'))


def backward(apps, schema_editor):
    StoredFile = apps.get_model('core', 'StoredFile')
    StoredFilePart = apps.get_model('core', 'StoredFilePart')
    if StoredFile._base_manager.filter(part_count__gt=1).exists():
        raise RuntimeError('Files stored in several parts exist; this migration cannot be reversed '
                           'without losing their part locations.')
    PartReplica = apps.get_model('core', 'PartReplica')
    PartReplica.objects.filter(part__file__isnull=False).delete()
    StoredFilePart.objects.filter(file__isnull=False).delete()
    StoredFile._base_manager.update(part_size=None)


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0024_split_upload_parts'),
    ]

    operations = [
        migrations.RunPython(forward, backward, elidable=False),
    ]
