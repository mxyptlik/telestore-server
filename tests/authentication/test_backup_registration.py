"""Room provisioning must supply destinations to the verified backup worker."""
from importlib import import_module
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings

from authentication.views import _create_user_with_dining_room, assign_user_to_dining_room
from core.backup import ensure_room_backup_destination
from core.models import BackupDestination, BackupRun, DiningRoom, DiningRoomMember, RoomProvision, StoredFile, TelegramChannel, User
from core.recovery import backup_file


class RoomBackupRegistrationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='backup-customer')
        self.primary = TelegramChannel.objects.create(name='Primary', chat_id='-100101')
        self.backup = TelegramChannel.objects.create(name='Backup', chat_id='-100102')

    def room(self):
        return DiningRoom.objects.create(name='Room', current_channel=self.primary, backup_channel=self.backup)

    def test_new_room_provisioning_registers_its_created_backup_channel(self):
        with patch('authentication.views.create_telegram_channel', side_effect=[('-100201', 'primary-link'), ('-100202', 'backup-link')]), patch('authentication.views.add_bots_to_channel'):
            user = _create_user_with_dining_room(full_name='New', email='new@example.test', password='test')
        room = DiningRoomMember.objects.get(user=user).dining_room
        self.assertEqual(BackupDestination.objects.get(room=room).channel, room.backup_channel)

    @patch('authentication.views.add_bots_to_channel')
    @patch('authentication.views.create_telegram_channel')
    def test_signup_retry_reuses_primary_after_backup_failure(self, create, add_bots):
        create.side_effect = [('-100201', 'primary-link'), RuntimeError('timeout'), ('-100202', 'backup-link')]
        account = {'full_name': 'New', 'email': 'new@example.test', 'password': 'test'}
        with self.assertRaisesRegex(RuntimeError, 'timeout'):
            _create_user_with_dining_room(**account)
        self.assertFalse(User.objects.filter(email=account['email']).exists())
        draft = RoomProvision.objects.get(active=True)
        self.assertEqual(draft.primary_channel.chat_id, '-100201')
        self.assertIsNone(draft.backup_channel)
        output = StringIO()
        call_command('resume_room_provision', stdout=output)
        self.assertIn('Resumed provisioning', output.getvalue())
        user = _create_user_with_dining_room(**account)
        room = DiningRoomMember.objects.get(user=user).dining_room
        self.assertEqual(room.current_channel_id, draft.primary_channel_id)
        self.assertEqual(room.backup_channel.chat_id, '-100202')
        self.assertEqual(create.call_args_list[1], create.call_args_list[2])
        self.assertFalse(RoomProvision.objects.filter(active=True).exists())

    @override_settings(BACKUP_REPLICA_TARGET=1)
    def test_joining_existing_room_supplies_destination_to_worker(self):
        room = self.room()
        self.assertEqual(assign_user_to_dining_room(self.user), room)
        file = StoredFile.objects.create(file_id='registration-test', original_filename='test.txt', uploader=self.user, channel=self.primary, size_bytes=12)
        with patch('core.recovery.copy_to', return_value='success') as copy:
            self.assertEqual(backup_file(file.pk, BackupRun.objects.create()), 'success')
        self.assertEqual(copy.call_args.args[1], self.backup)
        room.refresh_from_db()
        self.assertEqual(room.current_channel, self.primary)
        self.assertEqual(room.backup_channel, self.backup)

    def test_existing_membership_repairs_missing_destination_idempotently(self):
        room = self.room()
        DiningRoomMember.objects.create(user=self.user, dining_room=room)
        for _ in range(2):
            self.assertEqual(assign_user_to_dining_room(self.user), room)
        self.assertEqual(BackupDestination.objects.filter(room=room).count(), 1)
        self.assertEqual(DiningRoomMember.objects.filter(user=self.user).count(), 1)

    def test_assignment_preserves_disabled_and_additional_destinations(self):
        room = self.room()
        destination = BackupDestination.objects.create(room=room, channel=self.backup, enabled=False)
        extra = TelegramChannel.objects.create(name='Extra', chat_id='-100103')
        BackupDestination.objects.create(room=room, channel=extra)
        assign_user_to_dining_room(self.user)
        destination.refresh_from_db()
        self.assertFalse(destination.enabled)
        self.assertEqual(BackupDestination.objects.filter(room=room).count(), 2)

    def test_room_without_backup_channel_is_not_given_an_arbitrary_destination(self):
        room = DiningRoom.objects.create(name='No backup', current_channel=self.primary)
        self.assertIsNone(ensure_room_backup_destination(room))
        self.assertFalse(BackupDestination.objects.exists())

    def test_backfill_repairs_only_missing_registrations_and_is_repeatable(self):
        missing = self.room()
        disabled_room = self.room()
        disabled = BackupDestination.objects.create(room=disabled_room, channel=self.backup, enabled=False)
        no_backup = DiningRoom.objects.create(name='No backup')
        migration = import_module('core.migrations.0019_register_room_backup_destinations')
        for _ in range(2):
            migration.register_missing_destinations(apps, SimpleNamespace(connection=connection))
        self.assertTrue(BackupDestination.objects.get(room=missing, channel=self.backup).enabled)
        disabled.refresh_from_db()
        self.assertFalse(disabled.enabled)
        self.assertEqual(BackupDestination.objects.count(), 2)
        self.assertFalse(BackupDestination.objects.filter(room=no_backup).exists())
