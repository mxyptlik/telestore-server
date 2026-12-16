from django.core.management.base import BaseCommand, CommandError
from core.models import DiningRoom


class Command(BaseCommand):
    help = 'Update the configured primary channel chat ID for an explicitly selected room.'

    def add_arguments(self, parser):
        parser.add_argument('--room-id', type=int, required=True)
        parser.add_argument('--chat-id', required=True)

    def handle(self, *args, **options):
        chat_id = options['chat_id'].strip()
        if not chat_id.lstrip('-').isdigit():
            raise CommandError('Provide a numeric Telegram channel chat ID.')
        try:
            room = DiningRoom.objects.select_related('current_channel').get(pk=options['room_id'])
        except DiningRoom.DoesNotExist as exc:
            raise CommandError('Dining room not found.') from exc
        if not room.current_channel_id:
            raise CommandError('This dining room has no primary channel.')
        channel = room.current_channel
        channel.chat_id = chat_id
        channel.save(update_fields=['chat_id'])
        self.stdout.write(self.style.SUCCESS(f'Updated primary channel {channel.pk} for room {room.pk}.'))
