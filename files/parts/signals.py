"""Keep the part row of a one-part file in step with the file's own fields.

Every file has part rows (migration 0025 created them for existing files).
For one-part files the file's own fields stay the source of truth for reads
(INV-PRT-008); this mirror only keeps reference checks and monitors complete
when a legacy path creates a file or moves its primary (restore). Bulk
``.update()`` calls bypass signals; the monitor single_part_mirrors_file
reports any drift.
"""
from django.db.models.signals import post_save
from django.dispatch import receiver

from core.models import StoredFile, StoredFilePart


def mirror_single_part(file):
    if (file.part_count or 1) != 1:
        return
    values = {'offset': 0, 'size': max(0, file.size_bytes or 0), 'channel_id': file.channel_id,
              'message_id': file.message_id, 'telegram_file_id': file.file_id or ''}
    part = StoredFilePart.objects.filter(file=file, index=0).first()
    if part is None:
        StoredFilePart.objects.create(file=file, index=0, state=StoredFilePart.STATE_STORED,
                                      staging_deleted=True, stored_at=file.created_at,
                                      telegram_document_id=file.telegram_document_id or '', **values)
        return
    changed = {key: value for key, value in values.items() if getattr(part, key) != value}
    if changed:
        StoredFilePart.objects.filter(pk=part.pk).update(**changed)


@receiver(post_save, sender=StoredFile, dispatch_uid='files.parts.single_part_mirror')
def stored_file_saved(sender, instance, raw=False, **kwargs):
    if raw or getattr(instance, '_split_parts', False):
        return
    mirror_single_part(instance)
