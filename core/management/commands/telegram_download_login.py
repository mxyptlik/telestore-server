import asyncio
import sys

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.download_login import LOCK_TIMEOUT_SECONDS, login_rejected, session_exists
from core.features import enabled
from core.models import TelegramChannel


class Command(BaseCommand):
    help = ('Sign the storage account in a second time, for downloads only. '
            'Telegram sends a code that you type here. --check tests an existing login.')

    def add_arguments(self, parser):
        parser.add_argument('--check', action='store_true', help='Test the saved login; never asks for a code.')

    def handle(self, *args, **options):
        from core.telegram_utils import TelegramSessionBusyError
        if options['check'] and not session_exists():
            raise CommandError('There is no download login yet. Run this command without --check.')
        if not options['check'] and not sys.stdin.isatty():
            raise CommandError('Run this in an interactive terminal: Telegram asks for a code.')
        chat_ids = list(TelegramChannel.objects.filter(is_active=True, is_banned=False)
                        .values_list('chat_id', flat=True))
        try:
            missing = asyncio.run(self._open(interactive=not options['check'], chat_ids=chat_ids))
        except TelegramSessionBusyError:
            raise CommandError('The download login is in use by the web server. It is working, or stop the '
                               'web server first to sign in again.') from None
        except Exception as exc:
            if login_rejected(exc):
                raise CommandError('Telegram no longer accepts this login. Run this command without --check.') from None
            raise CommandError(f'The download login could not be opened ({type(exc).__name__}).') from None
        if missing:
            raise CommandError(f'The login works but cannot open {missing} of {len(chat_ids)} storage channels. '
                               'It must be the same Telegram account as the transfer login.')
        self.stdout.write(self.style.SUCCESS(f'Download login works for {len(chat_ids)} storage channel(s).'))
        if not enabled('download_login'):
            self.stdout.write('To use it, set FEATURE_DOWNLOAD_LOGIN=True and restart the web server.')

    async def _open(self, *, interactive, chat_ids):
        from core.telegram_utils import disconnect_client, get_user_client
        client = await get_user_client(interactive=interactive, lock_timeout=LOCK_TIMEOUT_SECONDS,
                                       session_name=settings.TELEGRAM_DOWNLOAD_SESSION_NAME)
        try:
            # Also fills the new session's channel list, so first downloads start sooner.
            reachable = {str(dialog.id).removeprefix('-100') for dialog in await client.get_dialogs()}
            return sum(str(chat_id).removeprefix('-100') not in reachable for chat_id in chat_ids)
        finally:
            await disconnect_client(client)
