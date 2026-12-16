import os

import requests
from decouple import config
from django.core.management.base import BaseCommand, CommandError

from core.models import Bot


class Command(BaseCommand):
    help = "Create or update a Bot record from environment variables."

    def add_arguments(self, parser):
        parser.add_argument(
            "--inactive",
            action="store_true",
            help="Create or update the bot as inactive instead of active.",
        )

    def handle(self, *args, **options):
        token_pool = [
            token.strip()
            for token in self._read_setting("TELEGRAM_BOT_TOKENS").split(",")
            if token.strip()
        ]
        if token_pool:
            synced_count = 0
            for token in token_pool:
                self._sync_bot(token=token, options=options, pool_mode=True)
                synced_count += 1
            self.stdout.write(self.style.SUCCESS(f"Synced {synced_count} bot(s) from TELEGRAM_BOT_TOKENS."))
            return

        token = self._read_setting("TELEGRAM_BOT_TOKEN")
        self._sync_bot(token=token, options=options, pool_mode=False)

    def _sync_bot(self, *, token: str, options, pool_mode: bool):
        username = "" if pool_mode else self._read_setting("TELEGRAM_BOT_USERNAME")
        name = "" if pool_mode else self._read_setting("TELEGRAM_BOT_NAME")

        if not token:
            raise CommandError("Missing TELEGRAM_BOT_TOKEN in environment.")

        bot_info = {}
        if not username or not name:
            bot_info = self._fetch_bot_info(token)

        resolved_username = (username or bot_info.get("username") or "").strip().lstrip("@")
        if not resolved_username:
            raise CommandError(
                "Bot username is missing. Set TELEGRAM_BOT_USERNAME or ensure getMe returns a username."
            )

        resolved_name = (name or bot_info.get("first_name") or "TeleStore Bot").strip()
        is_active = not options["inactive"]

        bot, created = Bot.objects.update_or_create(
            token=token,
            defaults={
                "username": resolved_username,
                "name": resolved_name,
                "is_active": is_active,
            },
        )

        status = "created" if created else "updated"
        state = "active" if bot.is_active else "inactive"
        self.stdout.write(
            self.style.SUCCESS(
                f"Bot {status}: name='{bot.name}', username='@{bot.username}', state={state}."
            )
        )

    @staticmethod
    def _read_setting(key: str) -> str:
        raw_value = config(key, default=os.getenv(key, ""))
        if raw_value is None:
            return ""
        return str(raw_value).strip()

    @staticmethod
    def _fetch_bot_info(token: str) -> dict:
        from core.telegram_utils import telegram_bot_api_url
        url = telegram_bot_api_url(token, 'getMe')
        try:
            response = requests.get(url, timeout=15)
        except requests.RequestException:
            raise CommandError("Failed to connect to Telegram getMe.") from None

        try:
            data = response.json()
        except ValueError:
            raise CommandError("Telegram getMe returned invalid JSON.") from None

        if not response.ok or not isinstance(data, dict) or not data.get("ok"):
            raise CommandError(f"Telegram getMe failed (HTTP {response.status_code}).")

        result = data.get("result")
        if not isinstance(result, dict):
            raise CommandError("Telegram getMe returned invalid bot details.")
        return result
