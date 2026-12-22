"""A scriptable, deterministic stand-in for Telegram (Evaluation Philosophy, layer L5).

TeleStore talks to Telegram through a handful of functions in
``core/telegram_utils.py``. Several modules import those functions by name
(``from core.telegram_utils import ...``), so the fake replaces each one in
every module that holds a reference. Everything above that seam (the bot pool,
upload tasks, outbox, reconciliation, recovery, download views) runs for real.

Usage::

    from tests.support.fake_telegram import FakeTelegram, FloodWait, Timeout

    with FakeTelegram(seed=7) as telegram:
        telegram.script(FloodWait(30), Timeout(delivered=True), 'ok')
        ...  # drive uploads through the real views and tasks
        assert telegram.sends == 3
        assert telegram.messages_for_operation(token)  # what actually landed

Outcomes for the next sends are consumed in order (``script``). When the script
is empty, ``fault_rate`` decides: with that probability a fault is drawn from
``fault_kinds`` using a seeded ``random.Random``, so a failing run is replayed
exactly by reusing its seed. With the default ``fault_rate=0`` every send works.

Outcomes:

``'ok'``                 the message is stored and its receipt returned.
``Fail(message)``        the provider refuses before storing anything.
``FloodWait(seconds)``   Telegram asks to wait: a Bot API 429 text on the bot path,
                         ``telethon.errors.FloodWaitError`` on the user-session path.
``Timeout(delivered)``   the reply is lost. ``delivered=True`` means Telegram did
                         store the message (only reconciliation can tell).
``Duplicate()``          Telegram delivers the send twice (two messages, same caption).
``Lose()``               a receipt is returned but the message later vanishes.

The fake never touches the network, real sessions or secrets.
"""
from __future__ import annotations

import asyncio
import hashlib
import contextlib
import itertools
import random
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator
from unittest import mock


@dataclass(frozen=True)
class Fail:
    message: str = 'Bad Request: provider refused the upload'
    chat_not_found: bool = False


@dataclass(frozen=True)
class FloodWait:
    seconds: int = 30


@dataclass(frozen=True)
class Timeout:
    delivered: bool = False


@dataclass(frozen=True)
class Duplicate:
    pass


@dataclass(frozen=True)
class Lose:
    pass


OK = 'ok'
DEFAULT_FAULTS = (Fail(), FloodWait(5), Timeout(False), Timeout(True), Duplicate(), Lose())


@dataclass
class FakeMessage:
    chat_id: str
    message_id: int
    file_id: str
    data: bytes
    caption: str
    transport: str
    deleted: bool = False


@dataclass
class SendRecord:
    transport: str
    chat_id: str
    operation_token: str | None
    size: int
    outcome: Any
    message_ids: list[int] = field(default_factory=list)


def _normalize_chat(chat_id) -> str:
    text = str(chat_id)
    return text if text.startswith('-100') else f'-100{text}'


class FakeTelegram:
    """In-memory Telegram channels plus a fault script. Use as a context manager."""

    # (module, attribute) pairs patched on enter; missing ones are skipped so the
    # fake keeps working when code moves between modules.
    SEAMS = {
        'upload_file_to_telegram': ('core.telegram_utils', 'files.views'),
        'ensure_bot_in_channel': ('core.telegram_utils', 'files.views'),
        'upload_file_via_user_client_async': ('core.telegram_utils', 'core.tasks'),
        'upload_file_via_owned_session_async': ('core.telegram_utils', 'core.tasks'),
        'upload_file_via_user_client': ('core.telegram_utils', 'files.views'),
        'find_message_by_operation_token': ('core.telegram_utils', 'core.management.commands.reconcile_upload_receipt'),
        'delete_message_via_user_client': ('core.telegram_utils', 'core.recovery', 'files.views'),
        'delete_message_via_bot': ('core.telegram_utils', 'files.views'),
        'get_file_from_telegram': ('core.telegram_utils', 'files.views'),
        'stream_file_via_user_client': ('core.telegram_utils', 'files.views'),
        'inspect_copy': ('core.recovery',),
    }

    def __init__(self, seed: int = 0, *, fault_rate: float = 0.0, fault_kinds=DEFAULT_FAULTS,
                 flood_sleeps: bool = False):
        if not 0 <= fault_rate <= 1:
            raise ValueError('fault_rate must be between 0 and 1')
        self.seed = seed
        self.rng = random.Random(seed)
        self.fault_rate = fault_rate
        self.fault_kinds = tuple(fault_kinds)
        self.flood_sleeps = flood_sleeps
        self.messages: dict[tuple[str, int], FakeMessage] = {}
        self.sends: list[SendRecord] = []
        self.deletes: list[tuple[str, int]] = []
        self._script: list[Any] = []
        self._ids = itertools.count(1001)
        self._lock = threading.Lock()
        self._patches: list[Any] = []

    # -- scripting -------------------------------------------------------
    def script(self, *outcomes) -> 'FakeTelegram':
        """Queue outcomes for the next sends, in order."""
        for outcome in outcomes:
            if outcome != OK and not isinstance(outcome, (Fail, FloodWait, Timeout, Duplicate, Lose)):
                raise TypeError(f'unknown outcome {outcome!r}')
        self._script.extend(outcomes)
        return self

    def _next_outcome(self):
        with self._lock:
            if self._script:
                return self._script.pop(0)
            if self.fault_rate and self.rng.random() < self.fault_rate:
                return self.rng.choice(self.fault_kinds)
            return OK

    # -- inspection ------------------------------------------------------
    def live_messages(self, chat_id=None) -> list[FakeMessage]:
        chat = None if chat_id is None else _normalize_chat(chat_id)
        return [m for m in self.messages.values() if not m.deleted and (chat is None or m.chat_id == chat)]

    def messages_for_operation(self, token) -> list[FakeMessage]:
        marker = f'TeleStore operation:{token}'
        return [m for m in self.live_messages() if m.caption == marker or m.caption.endswith('\n' + marker)]

    def message(self, chat_id, message_id) -> FakeMessage | None:
        found = self.messages.get((_normalize_chat(chat_id), int(message_id)))
        return None if found is None or found.deleted else found

    def inspect_copy(self, channel, message_id):
        """core.recovery.inspect_copy: size and document identity of a live copy."""
        if not message_id:
            return None
        found = self.message(channel.chat_id, message_id)
        if found is None:
            return None
        return {'size': len(found.data), 'document_id': int(hashlib.sha256(found.file_id.encode()).hexdigest()[:12], 16)}

    def by_file_id(self, file_id) -> FakeMessage | None:
        return next((m for m in self.live_messages() if m.file_id == str(file_id)), None)

    # -- the send primitive ------------------------------------------------
    def _send(self, transport: str, path, chat_id, operation_token, caption: str):
        data = Path(path).read_bytes()
        chat = _normalize_chat(chat_id)
        outcome = self._next_outcome()
        record = SendRecord(transport, chat, operation_token, len(data), outcome)
        self.sends.append(record)

        def store(keep=True):
            message_id = next(self._ids)
            message = FakeMessage(chat, message_id, f'fake-doc-{message_id}', data, caption, transport,
                                  deleted=not keep)
            self.messages[(chat, message_id)] = message
            record.message_ids.append(message_id)
            return message

        if isinstance(outcome, Fail):
            from core.telegram_utils import ChatNotFoundError
            raise (ChatNotFoundError if outcome.chat_not_found else Exception)(outcome.message)
        if isinstance(outcome, FloodWait):
            if transport == 'bot':
                raise Exception(f'Too Many Requests: retry after {outcome.seconds}')
            from telethon.errors import FloodWaitError
            raise FloodWaitError(request=None, capture=outcome.seconds)
        if isinstance(outcome, Timeout):
            if outcome.delivered:
                store()
            from core.telegram_utils import TelegramSendOutcomeUnknown
            if transport == 'bot':
                raise TelegramSendOutcomeUnknown('Telegram did not confirm the upload.')
            raise TimeoutError('Telegram did not answer in time')
        if isinstance(outcome, Duplicate):
            first = store()
            store()
            return first
        if isinstance(outcome, Lose):
            return store(keep=False)
        return store()

    # -- replacements for the seam functions ---------------------------------
    def upload_file_to_telegram(self, file_path, mime_type, bot_token, chat_id, operation_token=None):
        caption = f'TeleStore operation:{operation_token}' if operation_token else ''
        message = self._send('bot', file_path, chat_id, operation_token, caption)
        return message.file_id, message.message_id

    def ensure_bot_in_channel(self, bot_token, chat_id):
        return True

    async def upload_file_via_user_client_async(self, file_path, filename, chat_id, operation_token=None):
        caption = f'Filename: {filename}' + (f'\nTeleStore operation:{operation_token}' if operation_token else '')
        message = self._send('user_client', file_path, chat_id, operation_token, caption)
        return message.file_id, str(message.message_id)

    async def upload_file_via_owned_session_async(self, file_path, filename, chat_id, operation_token=None, *,
                                                  before_publish=None):
        if before_publish is not None:
            await before_publish()
        return await self.upload_file_via_user_client_async(file_path, filename, chat_id, operation_token)

    def upload_file_via_user_client(self, file_path, filename, chat_id):
        return asyncio.run(self.upload_file_via_user_client_async(file_path, filename, chat_id))

    def find_message_by_operation_token(self, chat_id, operation_token, limit=100, *, timeout=30):
        found = [m for m in self.messages_for_operation(operation_token) if m.chat_id == _normalize_chat(chat_id)]
        if len(found) != 1:  # the real lookup refuses ambiguous duplicates
            return None
        message = found[0]
        return {'message_id': message.message_id, 'file_id': message.file_id,
                'transport': 'user_client_reconciled', 'operation_id': str(operation_token),
                'size_bytes': len(message.data)}

    def delete_message_via_user_client(self, chat_id, message_id):
        self.deletes.append((_normalize_chat(chat_id), int(message_id)))
        message = self.messages.get((_normalize_chat(chat_id), int(message_id)))
        if message is not None:
            message.deleted = True
        return True

    def delete_message_via_bot(self, chat_id, message_id, bot_token):
        return self.delete_message_via_user_client(chat_id, message_id)

    def get_file_from_telegram(self, file_id, bot_token):
        if self.by_file_id(file_id) is None:
            raise Exception('Bad Request: file not found')
        return f'fake-telegram://file/{file_id}'

    def stream_file_via_user_client(self, message_id, chat_id, file_size, offset=0, length=None, chunk_size=None):
        message = self.message(chat_id, message_id)
        if message is None:
            raise Exception('Telegram message not found')
        end = len(message.data) if length is None else offset + length
        return iter([message.data[offset:end]])

    def _requests_get(self, original):
        def get(url, *args, **kwargs):
            if not str(url).startswith('fake-telegram://file/'):
                return original(url, *args, **kwargs)
            message = self.by_file_id(str(url).rsplit('/', 1)[1])
            return _FakeHTTPResponse(message.data if message else None, kwargs.get('headers') or {})
        return get

    # -- installation ----------------------------------------------------------
    def __enter__(self) -> 'FakeTelegram':
        import importlib

        for name, modules in self.SEAMS.items():
            for module_name in modules:
                try:
                    module = importlib.import_module(module_name)
                except ImportError:
                    continue
                if hasattr(module, name):
                    patcher = mock.patch.object(module, name, getattr(self, name))
                    patcher.start()
                    self._patches.append(patcher)
        import files.views
        patcher = mock.patch.object(files.views.requests, 'get', self._requests_get(files.views.requests.get))
        patcher.start()
        self._patches.append(patcher)
        if not self.flood_sleeps:
            patcher = mock.patch('core.telegram_utils.asyncio.sleep', _no_sleep)
            patcher.start()
            self._patches.append(patcher)
        return self

    def __exit__(self, *exc) -> None:
        while self._patches:
            self._patches.pop().stop()


async def _no_sleep(delay, result=None):
    return result


class _FakeHTTPResponse:
    def __init__(self, data: bytes | None, headers: dict):
        self.data = data
        self.ok = data is not None
        self.status_code = 200 if self.ok else 404
        self.headers = {}
        if self.ok and 'Range' in headers:
            start, end = headers['Range'].split('=', 1)[1].split('-')
            start, end = int(start), int(end)
            self.headers['Content-Range'] = f'bytes {start}-{end}/{len(data)}'
            self.data = data[start:end + 1]
            self.status_code = 206

    def iter_content(self, chunk_size=8192) -> Iterator[bytes]:
        for start in range(0, len(self.data or b''), chunk_size):
            yield self.data[start:start + chunk_size]

    def close(self) -> None:
        pass


@contextlib.contextmanager
def fake_telegram(**kwargs) -> Iterator[FakeTelegram]:
    """Function form of ``with FakeTelegram(...)``."""
    with FakeTelegram(**kwargs) as telegram:
        yield telegram
