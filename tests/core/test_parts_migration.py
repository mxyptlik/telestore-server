"""Migration 0025: every existing file becomes a one-part file, reversibly (INV-PRT-008)."""
import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [('core', '0023_resumable_parallel_chunks')]
AFTER = [('core', '0025_existing_files_become_one_part')]


def migrate(target):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(target)
    return executor.loader.project_state(target).apps


@pytest.mark.invariant('INV-PRT-008')
class OnePartMigrationTests(TransactionTestCase):
    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def make_files(self, apps):
        User = apps.get_model('core', 'User')
        Channel = apps.get_model('core', 'TelegramChannel')
        StoredFile = apps.get_model('core', 'StoredFile')
        user = User.objects.create(username='migration-owner')
        channel = Channel.objects.create(name='m', chat_id='-1001')
        live = StoredFile.objects.create(file_id='BQAD-live', message_id=11, original_filename='a.bin',
                                         size_bytes=5, uploader=user, channel=channel, is_large_file=True,
                                         telegram_document_id='doc-11')
        trashed = StoredFile.objects.create(file_id='BQAD-old', message_id=None, original_filename='b.bin',
                                            size_bytes=0, uploader=user, channel=channel)
        return live.pk, trashed.pk

    def test_forward_creates_one_stored_part_per_file_and_backward_removes_them(self):
        apps = migrate(BEFORE)
        live, empty = self.make_files(apps)
        apps = migrate(AFTER)
        StoredFile = apps.get_model('core', 'StoredFile')
        Part = apps.get_model('core', 'StoredFilePart')
        for pk in (live, empty):
            stored = StoredFile._base_manager.get(pk=pk)
            part = Part.objects.get(file_id=pk)
            self.assertEqual((stored.part_count, stored.part_size), (1, stored.size_bytes))
            self.assertEqual((part.index, part.offset, part.size, part.state), (0, 0, stored.size_bytes, 'stored'))
            self.assertEqual((part.channel_id, part.message_id), (stored.channel_id, stored.message_id))
            self.assertEqual(part.telegram_file_id, stored.file_id)
            self.assertTrue(part.staging_deleted)
        self.assertEqual(Part.objects.get(file_id=live).telegram_document_id, 'doc-11')
        apps = migrate(BEFORE)
        StoredFile = apps.get_model('core', 'StoredFile')
        self.assertEqual(StoredFile._base_manager.count(), 2)
        self.assertEqual(StoredFile._base_manager.get(pk=live).message_id, 11)
        # Forward again is idempotent.
        apps = migrate(AFTER)
        self.assertEqual(apps.get_model('core', 'StoredFilePart').objects.count(), 2)

    def test_backward_refuses_while_multi_part_files_exist(self):
        apps = migrate(AFTER)
        User = apps.get_model('core', 'User')
        StoredFile = apps.get_model('core', 'StoredFile')
        user = User.objects.create(username='split-owner')
        channel = apps.get_model('core', 'TelegramChannel').objects.create(name='m', chat_id='-1002')
        StoredFile._base_manager.create(file_id='tsp_x', original_filename='big', size_bytes=10,
                                        uploader=user, channel=channel, part_count=2, part_size=5)
        with self.assertRaisesRegex(RuntimeError, 'several parts'):
            migrate(BEFORE)
