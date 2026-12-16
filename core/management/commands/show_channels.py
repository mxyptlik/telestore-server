from django.core.management.base import BaseCommand
from core.models import TelegramChannel, DiningRoom


class Command(BaseCommand):
    help = 'List configured Telegram channels and dining-room channel assignments.'

    def handle(self, *args, **options):
        self.stdout.write('Telegram channels')
        for channel in TelegramChannel.objects.order_by('pk'):
            self.stdout.write(f'{channel.pk}: {channel.name} chat_id={channel.chat_id} active={channel.is_active}')
        self.stdout.write('Dining rooms')
        for room in DiningRoom.objects.order_by('pk'):
            self.stdout.write(f'{room.pk}: {room.name} primary={room.current_channel_id} backup={room.backup_channel_id}')
