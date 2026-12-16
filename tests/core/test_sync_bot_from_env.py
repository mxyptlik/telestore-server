from io import StringIO
from unittest.mock import Mock

import pytest
import requests
from django.core.management import call_command
from django.core.management.base import CommandError

from core.management.commands import sync_bot_from_env
from core.models import Bot


TOKEN = "123456:fake-token-for-command-tests"


@pytest.mark.parametrize(
    ("status", "ok", "document", "expected"),
    [
        (401, False, {"description": TOKEN}, "Telegram getMe failed"),
        (200, True, [], "Telegram getMe failed"),
        (200, True, {"ok": True, "result": None}, "invalid bot details"),
    ],
)
def test_get_me_rejects_bad_responses_without_provider_body(monkeypatch, status, ok, document, expected):
    response = Mock(status_code=status, ok=ok, text=TOKEN)
    response.json.return_value = document
    monkeypatch.setattr(sync_bot_from_env.requests, "get", Mock(return_value=response))

    with pytest.raises(CommandError, match=expected) as caught:
        sync_bot_from_env.Command._fetch_bot_info(TOKEN)

    assert TOKEN not in str(caught.value)


def test_get_me_hides_connection_url(monkeypatch):
    failure = requests.ConnectionError(f"Connection failed: /bot{TOKEN}/getMe")
    monkeypatch.setattr(sync_bot_from_env.requests, "get", Mock(side_effect=failure))

    with pytest.raises(CommandError, match="Failed to connect") as caught:
        sync_bot_from_env.Command._fetch_bot_info(TOKEN)

    assert TOKEN not in str(caught.value)
    assert caught.value.__suppress_context__


def test_sync_creates_bot_from_valid_provider_response(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    for name in ("TELEGRAM_BOT_TOKENS", "TELEGRAM_BOT_USERNAME", "TELEGRAM_BOT_NAME"):
        monkeypatch.setenv(name, "")
    response = Mock(ok=True)
    response.json.return_value = {"ok": True, "result": {"username": "fixture_bot", "first_name": "Fixture"}}
    monkeypatch.setattr(sync_bot_from_env.requests, "get", Mock(return_value=response))
    output = StringIO()

    try:
        call_command("sync_bot_from_env", stdout=output)

        assert Bot.objects.filter(token=TOKEN, username="fixture_bot", name="Fixture", is_active=True).exists()
        assert TOKEN not in output.getvalue()
    finally:
        Bot.objects.filter(token=TOKEN).delete()
