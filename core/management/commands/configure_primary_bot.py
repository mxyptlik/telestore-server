import os
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from core.models import Bot


class Command(BaseCommand):
    help = 'Update the selected bot token from BOT_TOKEN and deactivate other bots.'

    def add_arguments(self, parser):
        parser.add_argument('--bot-id', type=int, required=True)

    def handle(self, *args, **options):
        token = os.environ.get('BOT_TOKEN')
        if not token:
            raise CommandError('Set BOT_TOKEN in the process environment.')
        with transaction.atomic():
            if not Bot.objects.select_for_update().filter(pk=options['bot_id']).exists():
                raise CommandError('Bot not found; no bots changed.')
            Bot.objects.exclude(pk=options['bot_id']).update(is_active=False)
            Bot.objects.filter(pk=options['bot_id']).update(token=token, is_active=True)
        self.stdout.write(self.style.SUCCESS(f"Configured bot {options['bot_id']}; other bots deactivated."))
