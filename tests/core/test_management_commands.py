import importlib
import os
from io import StringIO
from unittest.mock import patch
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from core.models import Bot, DiningRoom, TelegramChannel


class MaintenanceCommandTests(TestCase):
    def setUp(self):
        self.bot = Bot.objects.create(name='First', username='first', token='old-token')
        self.other = Bot.objects.create(name='Second', username='second', token='other-token')

    def test_imports_have_no_database_side_effects(self):
        for name in ('show_channels', 'configure_primary_bot', 'update_channel'):
            importlib.import_module('core.management.commands.' + name)
        self.assertEqual(Bot.objects.filter(is_active=True).count(), 2)

    def test_unknown_bot_does_not_deactivate_existing_bots(self):
        with patch.dict(os.environ, {'BOT_TOKEN': 'replacement'}), self.assertRaises(CommandError):
            call_command('configure_primary_bot', bot_id=999999, stdout=StringIO())
        self.assertEqual(Bot.objects.filter(is_active=True).count(), 2)

    def test_explicit_primary_bot_update_does_not_print_token(self):
        output = StringIO()
        with patch.dict(os.environ, {'BOT_TOKEN': 'private-replacement'}):
            call_command('configure_primary_bot', bot_id=self.bot.pk, stdout=output)
        self.bot.refresh_from_db(); self.other.refresh_from_db()
        self.assertEqual(self.bot.token, 'private-replacement')
        self.assertTrue(self.bot.is_active)
        self.assertFalse(self.other.is_active)
        self.assertNotIn('private-replacement', output.getvalue())

    def test_update_channel_targets_selected_room_only(self):
        a = TelegramChannel.objects.create(name='A', chat_id='-100101')
        b = TelegramChannel.objects.create(name='B', chat_id='-100102')
        room = DiningRoom.objects.create(name='Room', current_channel=a)
        DiningRoom.objects.create(name='Other', current_channel=b)
        call_command('update_channel', room_id=room.pk, chat_id='-100103', stdout=StringIO())
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual(a.chat_id, '-100103')
        self.assertEqual(b.chat_id, '-100102')

    def test_show_channels_is_read_only(self):
        channel = TelegramChannel.objects.create(name='A', chat_id='-100101')
        DiningRoom.objects.create(name='Room', current_channel=channel)
        output = StringIO(); call_command('show_channels', stdout=output)
        self.assertIn('Room', output.getvalue())
        channel.refresh_from_db()
        self.assertEqual(channel.chat_id, '-100101')
