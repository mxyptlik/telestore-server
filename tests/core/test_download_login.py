"""The download login: real session locks, event loop and streams; fake Telethon client."""
import asyncio
import io
import os
import random
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings
from telethon.errors import AuthKeyUnregisteredError

from core import download_login, telegram_utils
from core.models import OperationalAlert, TelegramChannel
from core.telegram_utils import SessionFileLock, stream_file_via_user_client

ON = {'download_login': True, 'operational_alerts': True}
DOWNLOAD = settings.TELEGRAM_DOWNLOAD_SESSION_NAME
TRANSFER = settings.TELEGRAM_SESSION_NAME


class FakeAccount:
    """Creates clients that serve seeded bytes; one instance per test."""

    def __init__(self):
        self.opened, self.open_now, self.most_open = [], {}, {}
        self.connected = True
        self.authorized = True
        self.gate = None          # asyncio-safe: downloads wait while this Event is clear
        self.after_chunks = 0     # how many chunks are sent before waiting on the gate
        self.fail_at = {}         # message id -> chunk index that raises
        self.message_error = None
        self.closed_iterators = 0
        self.known_channels = True
        self.connect_calls = 0

    @staticmethod
    def content(message_id, size):
        return random.Random(message_id).randbytes(size)

    def __call__(self, session_name, *_args):
        return FakeClient(self, session_name)


class FakeChunks:
    def __init__(self, account, message_id, size, offset, request_size):
        self.account, self.message_id, self.size = account, message_id, size
        self.offset, self.request_size, self.index = offset, request_size, 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        gate = self.account.gate
        while gate is not None and self.index >= self.account.after_chunks and not gate.is_set():
            await asyncio.sleep(0.005)
        if self.account.fail_at.get(self.message_id) == self.index:
            raise ConnectionError('lost')
        if self.offset >= self.size:
            raise StopAsyncIteration
        data = self.account.content(self.message_id, self.size)[self.offset:self.offset + self.request_size]
        self.offset += len(data)
        self.index += 1
        await asyncio.sleep(0)
        return data

    async def close(self):
        self.account.closed_iterators += 1


class FakeClient:
    def __init__(self, account, session_name):
        self.account, self.session_name, self.live = account, session_name, False

    async def connect(self):
        self.account.connect_calls += 1
        self.account.connected = True
        if not self.live:
            self.live = True
            now = self.account.open_now
            self.account.opened.append(self.session_name)
            now[self.session_name] = now.get(self.session_name, 0) + 1
            most = self.account.most_open
            most[self.session_name] = max(most.get(self.session_name, 0), now[self.session_name])

    async def start(self, phone):
        await self.connect()

    async def is_user_authorized(self):
        return self.account.authorized or self.session_name != DOWNLOAD

    def is_connected(self):
        return self.live and self.account.connected

    async def get_entity(self, channel_id):
        if not self.account.known_channels:
            raise ValueError('unknown to this session')
        return channel_id

    async def get_dialogs(self):
        return [SimpleNamespace(id=-100123, entity='found')]

    async def get_messages(self, channel, ids):
        if self.account.message_error and self.session_name == DOWNLOAD:
            raise self.account.message_error
        return SimpleNamespace(media=SimpleNamespace(document=None, message_id=ids))

    def iter_download(self, media, *, offset, request_size, file_size):
        return FakeChunks(self.account, media.message_id, file_size, offset, request_size)

    async def disconnect(self):
        if self.live:
            self.live = False
            self.account.open_now[self.session_name] -= 1


class DownloadLoginCase:
    def setUp(self):
        super().setUp()
        self.account = FakeAccount()
        self.owner = download_login.DownloadLoginOwner()
        self.session_file = Path(f'{DOWNLOAD}.session')
        self.session_file.write_bytes(b'test placeholder')
        download_login._last_report.clear()
        for patcher in (patch.object(telegram_utils, 'TelegramClient', self.account),
                        patch.object(download_login, '_owner', self.owner)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.session_file.unlink, missing_ok=True)
        self.addCleanup(self.owner.shutdown)

    def stream(self, message_id=7, size=1000, **kwargs):
        kwargs.setdefault('chunk_size', 64)
        return stream_file_via_user_client(message_id, '123', size, **kwargs)

    def hold(self, after_chunks=0):
        self.account.gate, self.account.after_chunks = threading.Event(), after_chunks
        self.addCleanup(self.account.gate.set)

    def until(self, condition, message):
        deadline = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), deadline, message)
            time.sleep(0.01)

    def lock(self, session_name, timeout=0.3):
        return SessionFileLock(f'{session_name}.owner.lock', timeout).acquire()


@override_settings(FEATURE_FLAGS=ON, TELEGRAM_DOWNLOAD_KEEP_OPEN_SECONDS=60)
class SharedDownloadTests(DownloadLoginCase, SimpleTestCase):
    @pytest.mark.invariant('INV-DLD-004')
    def test_upload_login_stays_free_during_a_download(self):
        self.hold(after_chunks=1)
        stream = self.stream()
        self.addCleanup(stream.close)
        next(stream)
        self.lock(TRANSFER).release()
        self.assertEqual(self.account.opened, [DOWNLOAD])

    @pytest.mark.invariant('INV-DLD-004')
    @override_settings(FEATURE_FLAGS={'download_login': False})
    def test_feature_off_keeps_todays_behaviour(self):
        """The old blocking is real: this is what the feature removes."""
        self.hold(after_chunks=1)
        stream = self.stream()
        self.addCleanup(stream.close)
        next(stream)
        with self.assertRaises(telegram_utils.TelegramSessionBusyError):
            self.lock(TRANSFER)
        self.assertEqual(self.account.opened, [TRANSFER])

    @pytest.mark.invariant('INV-DLD-004')
    def test_download_starts_while_an_upload_holds_the_transfer_login(self):
        held = self.lock(TRANSFER)
        self.addCleanup(held.release)
        self.assertEqual(b''.join(self.stream()), self.account.content(7, 1000))

    @pytest.mark.invariant('INV-DLD-001')
    @pytest.mark.invariant('INV-TGA-001')
    def test_simultaneous_downloads_share_one_connection_and_keep_their_own_bytes(self):
        self.hold(after_chunks=1)
        rng = random.Random(20261223)
        wanted = []
        for message_id in range(1, 9):
            size = rng.randrange(1, 5000)
            offset = rng.randrange(size)
            wanted.append((message_id, size, offset, rng.randrange(1, size - offset + 1)))
        streams = [self.stream(m, s, offset=o, length=n) for m, s, o, n in wanted]
        results = [None] * len(streams)

        def read(index):
            results[index] = b''.join(streams[index])

        readers = [threading.Thread(target=read, args=(i,)) for i in range(len(streams))]
        for reader in readers:
            reader.start()
        self.account.gate.set()
        for reader in readers:
            reader.join(10)
        for result, (message_id, size, offset, length) in zip(results, wanted):
            self.assertEqual(result, self.account.content(message_id, size)[offset:offset + length])
        self.assertEqual(self.account.opened, [DOWNLOAD])
        self.assertEqual(self.account.closed_iterators, len(streams))

    @pytest.mark.invariant('INV-DLD-003')
    def test_a_closed_or_failed_download_leaves_the_others_running(self):
        self.hold(after_chunks=1)
        self.account.fail_at = {2: 1}
        kept, failed, closed = self.stream(1), self.stream(2), self.stream(3)
        next(closed)
        closed.close()
        self.account.gate.set()
        with self.assertRaisesRegex(RuntimeError, 'interrupted the download'):
            b''.join(failed)
        self.assertEqual(b''.join(kept), self.account.content(1, 1000))
        self.until(lambda: self.owner._users == 0, 'a finished download was still counted')
        self.assertEqual(self.account.opened, [DOWNLOAD])

    @pytest.mark.invariant('INV-DLD-003')
    def test_a_slow_reader_does_not_hold_up_another_download(self):
        slow = self.stream(1, 100_000)
        self.addCleanup(slow.close)
        next(slow)
        self.assertEqual(b''.join(self.stream(2)), self.account.content(2, 1000))

    def test_producer_wakes_as_soon_as_the_reader_makes_room(self):
        """Waiting by polling capped a fast connection at a few tens of MB/s."""
        real_sleep, waits = asyncio.sleep, []

        async def sleep(seconds):
            if seconds:
                waits.append(seconds)
            await real_sleep(seconds)

        with patch('core.telegram_utils.asyncio.sleep', sleep):
            self.assertEqual(b''.join(self.stream(size=6400)), self.account.content(7, 6400))
        self.assertEqual(waits, [])

    @pytest.mark.invariant('INV-DLD-003')
    def test_start_timeout_gives_the_connection_back(self):
        async def never(*_args, **_kwargs):
            await asyncio.Future()

        with patch.object(FakeClient, 'get_messages', never), \
                patch('core.telegram_utils.DOWNLOAD_START_TIMEOUT', 0.2), self.assertRaises(TimeoutError):
            self.stream()
        self.until(lambda: self.owner._users == 0, 'the timed-out download was still counted')
        self.assertEqual(b''.join(self.stream()), self.account.content(7, 1000))

    @pytest.mark.invariant('INV-DLD-003')
    def test_quiet_connection_closes_and_opens_again(self):
        with override_settings(TELEGRAM_DOWNLOAD_KEEP_OPEN_SECONDS=0.05):
            b''.join(self.stream())
            self.until(lambda: self.account.open_now[DOWNLOAD] == 0, 'the quiet connection stayed open')
            self.lock(DOWNLOAD).release()
            self.assertEqual(b''.join(self.stream()), self.account.content(7, 1000))
        self.assertEqual(self.account.opened, [DOWNLOAD, DOWNLOAD])

    @pytest.mark.invariant('INV-DLD-003')
    def test_quiet_close_checks_again_for_a_new_download(self):
        """The race in specs/session/DownloadLoginNoRecheck.cfg."""
        self.hold(after_chunks=1)
        stream = self.stream()
        self.addCleanup(stream.close)
        self.owner.submit(self.owner._close_if_unused).result(5)
        self.assertEqual(self.account.open_now[DOWNLOAD], 1)
        self.account.gate.set()
        self.assertEqual(b''.join(stream), self.account.content(7, 1000))

    def test_dropped_connection_is_replaced_when_idle(self):
        b''.join(self.stream())
        self.until(lambda: self.owner._users == 0, 'still counted')
        self.account.connected = False
        self.assertEqual(b''.join(self.stream()), self.account.content(7, 1000))
        self.assertEqual(self.account.opened, [DOWNLOAD, DOWNLOAD])
        self.assertEqual(self.account.most_open[DOWNLOAD], 1)

    def test_new_login_finds_a_channel_stored_without_its_prefix(self):
        self.account.known_channels = False
        self.assertEqual(b''.join(self.stream()), self.account.content(7, 1000))

    def test_shutdown_frees_the_login(self):
        b''.join(self.stream())
        self.owner.shutdown()
        self.assertEqual(self.account.open_now[DOWNLOAD], 0)
        self.lock(DOWNLOAD).release()


@override_settings(FEATURE_FLAGS=ON, TELEGRAM_DOWNLOAD_KEEP_OPEN_SECONDS=60)
class FallbackTests(DownloadLoginCase, TestCase):
    def assert_falls_back(self, code):
        self.assertEqual(b''.join(self.stream()), self.account.content(7, 1000))
        self.assertEqual(self.account.opened[-1], TRANSFER)
        self.assertEqual(list(OperationalAlert.objects.values_list('alert_code', flat=True)), [code])

    @pytest.mark.invariant('INV-TGA-001')
    def test_second_process_never_opens_a_login_in_use(self):
        held = self.lock(DOWNLOAD)
        self.addCleanup(held.release)
        with patch.object(download_login, 'LOCK_TIMEOUT_SECONDS', 0.1):
            self.assert_falls_back('download_login.used_by_another_process')
        self.assertNotIn(DOWNLOAD, self.account.opened)

    @pytest.mark.invariant('INV-TGA-002')
    def test_missing_login_is_not_created(self):
        self.session_file.unlink()
        self.assert_falls_back('download_login.login_needed')
        self.assertNotIn(DOWNLOAD, self.account.opened)
        self.assertFalse(self.session_file.exists())

    @pytest.mark.invariant('INV-TGA-002')
    def test_signed_out_login_falls_back(self):
        self.account.authorized = False
        self.assert_falls_back('download_login.login_needed')
        self.assertEqual(self.account.open_now[DOWNLOAD], 0)

    @pytest.mark.invariant('INV-TGA-002')
    def test_login_revoked_while_open_is_dropped(self):
        b''.join(self.stream())
        self.account.message_error = AuthKeyUnregisteredError(request=None)
        self.assert_falls_back('download_login.login_needed')
        self.until(lambda: self.account.open_now[DOWNLOAD] == 0, 'the revoked login stayed open')

    def test_other_errors_are_not_hidden_by_a_fallback(self):
        self.account.message_error = ConnectionError('Telegram is down')
        with self.assertRaises(ConnectionError):
            self.stream()
        self.assertNotIn(TRANSFER, self.account.opened)

    def test_repeated_fallbacks_alert_once_per_interval(self):
        self.session_file.unlink()
        for _ in range(3):
            b''.join(self.stream())
        self.assertEqual(OperationalAlert.objects.get().occurrence_count, 1)


class LoginCommandTests(DownloadLoginCase, TestCase):
    def setUp(self):
        super().setUp()
        TelegramChannel.objects.create(name='storage', chat_id='123')

    def run_command(self, *args):
        out = io.StringIO()
        call_command('telegram_download_login', *args, stdout=out)
        return out.getvalue()

    def test_check_reports_a_working_login_and_the_switch(self):
        output = self.run_command('--check')
        self.assertIn('works for 1 storage channel', output)
        self.assertIn('FEATURE_DOWNLOAD_LOGIN=True', output)
        self.assertEqual(self.account.open_now[DOWNLOAD], 0)

    def test_refuses_without_a_terminal_or_a_login(self):
        with patch('sys.stdin', io.StringIO()), self.assertRaisesRegex(CommandError, 'interactive terminal'):
            self.run_command()
        self.session_file.unlink()
        with self.assertRaisesRegex(CommandError, 'no download login yet'):
            self.run_command('--check')
        self.assertEqual(self.account.opened, [])

    def test_reports_an_account_that_cannot_open_a_channel(self):
        TelegramChannel.objects.create(name='other', chat_id='999')
        with self.assertRaisesRegex(CommandError, 'cannot open 1 of 2'):
            self.run_command('--check')

    def test_reports_rejected_and_busy_logins(self):
        self.account.authorized = False
        with self.assertRaisesRegex(CommandError, 'no longer accepts'):
            self.run_command('--check')
        held = self.lock(DOWNLOAD)
        self.addCleanup(held.release)
        with self.assertRaisesRegex(CommandError, 'in use by the web server'):
            self.run_command('--check')


class SessionNameTests(SimpleTestCase):
    @pytest.mark.invariant('INV-TGA-001')
    def test_the_two_logins_never_share_a_file(self):
        from TeleStore import settings as real
        self.assertNotEqual(os.path.normcase(real.TELEGRAM_DOWNLOAD_SESSION_NAME),
                            os.path.normcase(real.TELEGRAM_SESSION_NAME))
