"""Lifecycle per part: backup, restore, replica removal, purge (INV-PRT-004)."""
import random
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.test import TestCase, override_settings
from django.utils import timezone

from core import recovery
from core.models import (
    BackupDestination, BackupRun, DiningRoom, FileReplica, PartOrphan, PartReplica, StoredFile, StoredFilePart,
    TelegramChannel,
)
from files.parts import pipeline
from tests.files.parts_support import SplitFixture
from tests.files.test_parts_reads import stored_multi_part


@pytest.mark.invariant('INV-PRT-004')
@override_settings(FEATURE_FLAGS={'split_uploads': True, 'backup_jobs': True, 'replica_deletion': True,
                                  'file_deletion': True})
class MultiPartLifecycleTests(SplitFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.data = random.Random(3).randbytes(3 * 64 + 1)
        self.stored = stored_multi_part(self, self.data, 64)
        self.backup = TelegramChannel.objects.create(name='backup', chat_id='-100777')
        room = DiningRoom.objects.get(name='split parts')
        BackupDestination.objects.create(room=room, channel=self.backup)

    def primaries(self):
        return list(StoredFilePart.objects.filter(file=self.stored).order_by('index'))

    def download(self):
        response = self.client.get(f'/files/download/{self.stored.file_id}/')
        return b''.join(response.streaming_content)

    def back_up(self):
        run = BackupRun.objects.create(scope={'file_id': self.stored.file_id})
        self.assertEqual(recovery.backup_file(self.stored.pk, run), 'success')

    def test_backup_copies_every_part_and_restore_rebuilds_a_lost_primary(self):
        self.back_up()
        replicas = PartReplica.objects.filter(part__file=self.stored)
        self.assertEqual(replicas.count(), 4)
        self.assertTrue(all(r.status == 'verified' for r in replicas))
        self.assertEqual(FileReplica.objects.get(file=self.stored).status, 'verified')
        # Backing up again copies nothing new.
        before = len(self.telegram.messages)
        self.back_up()
        self.assertEqual(len(self.telegram.messages), before)
        # Lose the primary of part 1, trash, restore: the part is re-copied.
        lost = self.primaries()[1]
        self.telegram.lose(self.channel.chat_id, lost.message_id)
        recovery.soft_delete(self.stored.pk)
        recovery.restore(self.stored.pk, self.user)
        self.assertNotEqual(self.primaries()[1].message_id, lost.message_id)
        self.assertEqual(self.download(), self.data)

    def test_restore_without_a_copy_fails_and_changes_nothing(self):
        lost = self.primaries()[0]
        self.telegram.lose(self.channel.chat_id, lost.message_id)
        recovery.soft_delete(self.stored.pk)
        with self.assertRaises(recovery.RecoveryConflict):
            recovery.restore(self.stored.pk, self.user)
        self.assertIsNotNone(StoredFile.all_objects.get(pk=self.stored.pk).deleted_at)

    def test_moving_a_multi_part_file_to_another_channel_is_refused(self):
        self.user.is_staff = self.user.is_superuser = True
        self.user.save()
        recovery.soft_delete(self.stored.pk)
        with self.assertRaises(recovery.RecoveryConflict):
            recovery.restore(self.stored.pk, self.user, self.backup)

    def test_replica_removal_deletes_only_the_copies(self):
        self.back_up()
        umbrella = FileReplica.objects.get(file=self.stored)
        recovery.remove_replica(self.stored.pk, umbrella.pk, self.user)
        self.assertEqual(self.telegram.message_ids(self.backup.chat_id), [])
        self.assertEqual(len(self.telegram.message_ids(self.channel.chat_id)), 4)
        self.assertEqual(self.download(), self.data)

    def test_replica_removal_refuses_while_a_primary_is_missing(self):
        self.back_up()
        lost = self.primaries()[2]
        self.telegram.lose(self.channel.chat_id, lost.message_id)
        copies = self.telegram.message_ids(self.backup.chat_id)
        umbrella = FileReplica.objects.get(file=self.stored)
        with self.assertRaises(recovery.RecoveryConflict):
            recovery.remove_replica(self.stored.pk, umbrella.pk, self.user)
        self.assertEqual(self.telegram.message_ids(self.backup.chat_id), copies)
        self.assertFalse(PartOrphan.objects.exists())

    def test_purge_removes_parts_and_copies_through_the_queue(self):
        self.back_up()
        recovery.soft_delete(self.stored.pk)
        StoredFile.all_objects.filter(pk=self.stored.pk).update(recoverable_until=timezone.now() - timedelta(1))
        recovery.purge(self.stored.pk)
        self.assertEqual(self.telegram.messages, {})
        self.assertEqual(set(PartOrphan.objects.values_list('resolution', flat=True)), {'deleted'})

    def test_purge_keeps_a_message_another_file_still_uses(self):
        """A dedup-style link: a second live file shares part 0's message."""
        shared = self.primaries()[0]
        other = StoredFile.objects.create(file_id='BQAD-shared', message_id=shared.message_id,
                                          original_filename='o', size_bytes=shared.size, uploader=self.user,
                                          channel=self.channel, is_large_file=True)
        recovery.soft_delete(self.stored.pk)
        StoredFile.all_objects.filter(pk=self.stored.pk).update(recoverable_until=timezone.now() - timedelta(1))
        recovery.purge(self.stored.pk)
        self.assertEqual(self.telegram.message_ids(), [shared.message_id])
        self.assertEqual(PartOrphan.objects.get(message_id=shared.message_id).resolution, 'referenced')
        self.assertEqual(other.part_count, 1)


@pytest.mark.invariant('INV-PRT-004')
@override_settings(FEATURE_FLAGS={'split_uploads': True, 'replica_deletion': True, 'file_deletion': True},
                   BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=False)
class LegacyDeletionGuardTests(SplitFixture, TestCase):
    def test_legacy_purge_refuses_a_message_another_file_uses(self):
        first = StoredFile.objects.create(file_id='BQAD-1', message_id=5, original_filename='a', size_bytes=3,
                                          uploader=self.user, channel=self.channel, is_large_file=True)
        StoredFile.objects.create(file_id='BQAD-2', message_id=5, original_filename='b', size_bytes=3,
                                  uploader=self.user, channel=self.channel, is_large_file=True)
        recovery.soft_delete(first.pk)
        StoredFile.all_objects.filter(pk=first.pk).update(recoverable_until=timezone.now() - timedelta(1))
        with patch('core.recovery.delete_message_via_user_client') as delete:
            with self.assertRaises(recovery.RecoveryConflict):
                recovery.purge(first.pk)
        delete.assert_not_called()

    def test_message_references_sees_parts_of_active_uploads(self):
        data = b'x' * 70
        upload_id = self.create(data).json()['upload_id']
        part = StoredFilePart.objects.get(upload_id=upload_id, index=0)
        StoredFilePart.objects.filter(pk=part.pk).update(state='stored', channel=self.channel, message_id=99)
        self.assertEqual(pipeline.message_references(self.channel.pk, 99), ['part'])
        orphan = pipeline.queue_orphan(self.channel.pk, 99, 'test')
        self.assertEqual(pipeline.delete_orphan(orphan.pk, self.telegram), 'referenced')


@pytest.mark.invariant('INV-PRT-004')
@override_settings(FEATURE_FLAGS={'split_uploads': True, 'backup_jobs': True, 'replica_deletion': True,
                                  'file_deletion': True})
class DeletePathAuditTests(SplitFixture, TestCase):
    """Every Telegram-deleting path keeps a message something else still uses.

    The full list of paths is in specs/upload/README.md ("Delete-path audit").
    """

    def setUp(self):
        super().setUp()
        self.data = random.Random(5).randbytes(2 * 64 + 3)
        self.stored = stored_multi_part(self, self.data, 64)
        self.backup = TelegramChannel.objects.create(name='backup', chat_id='-100778')
        room = DiningRoom.objects.get(name='split parts')
        BackupDestination.objects.create(room=room, channel=self.backup)

    def expire(self, stored):
        recovery.soft_delete(stored.pk)
        StoredFile.all_objects.filter(pk=stored.pk).update(recoverable_until=timezone.now() - timedelta(1))

    def test_purge_keeps_a_message_a_trashed_file_still_uses(self):
        shared = StoredFilePart.objects.get(file=self.stored, index=1)
        trashed = StoredFile.objects.create(file_id='BQAD-trashed', message_id=shared.message_id,
                                            original_filename='t', size_bytes=shared.size, uploader=self.user,
                                            channel=self.channel, is_large_file=True)
        recovery.soft_delete(trashed.pk)        # a trash entry, recoverable
        self.expire(self.stored)
        recovery.purge(self.stored.pk)
        self.assertEqual(self.telegram.message_ids(), [shared.message_id])
        self.assertEqual(PartOrphan.objects.get(message_id=shared.message_id).resolution, 'referenced')

    def test_split_replica_removal_keeps_a_copy_another_file_uses(self):
        run = BackupRun.objects.create(scope={'file_id': self.stored.file_id})
        self.assertEqual(recovery.backup_file(self.stored.pk, run), 'success')
        copy = PartReplica.objects.get(part__file=self.stored, part__index=0, channel=self.backup)
        StoredFile.objects.create(file_id='BQAD-on-backup', message_id=copy.message_id, original_filename='c',
                                  size_bytes=copy.part.size, uploader=self.user, channel=self.backup,
                                  is_large_file=True)
        umbrella = FileReplica.objects.get(file=self.stored, channel=self.backup)
        recovery.remove_replica(self.stored.pk, umbrella.pk, self.user)
        self.assertEqual(self.telegram.message_ids(self.backup.chat_id), [copy.message_id])
        self.assertEqual(PartOrphan.objects.get(message_id=copy.message_id).resolution, 'referenced')

    def test_legacy_replica_removal_refuses_a_message_another_file_uses(self):
        legacy = StoredFile.objects.create(file_id='BQAD-legacy', message_id=7, original_filename='l',
                                           size_bytes=3, uploader=self.user, channel=self.channel,
                                           is_large_file=True)
        replica = FileReplica.objects.create(file=legacy, channel=self.backup, message_id=8, status='verified')
        StoredFile.objects.create(file_id='BQAD-uses-8', message_id=8, original_filename='m', size_bytes=3,
                                  uploader=self.user, channel=self.backup, is_large_file=True)
        with patch('core.recovery.source_for'), \
                patch('core.recovery.delete_message_via_user_client') as delete:
            with self.assertRaises(recovery.RecoveryConflict):
                recovery.remove_replica(legacy.pk, replica.pk, self.user)
        delete.assert_not_called()

    def test_orphan_queued_for_a_message_a_split_part_now_uses_is_kept(self):
        """The sweeper's deleter re-checks references (stale queue entry)."""
        part = StoredFilePart.objects.get(file=self.stored, index=0)
        orphan = pipeline.queue_orphan(part.channel_id, part.message_id, 'stale_entry')
        self.assertEqual(pipeline.delete_orphans(self.telegram), {'referenced': 1})
        self.assertIn(part.message_id, self.telegram.message_ids())
        self.assertEqual(PartOrphan.objects.get(pk=orphan.pk).resolution, 'referenced')
