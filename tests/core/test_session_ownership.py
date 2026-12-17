import asyncio
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from django.test import SimpleTestCase, override_settings

from core.telegram_utils import (
    SessionFileLock,
    TelegramUserSessionOwner,
    TelegramSessionBusyError,
    TelegramSessionAuthorizationError,
    _upload_file_with_client,
    _prepare_telegram_upload,
    disconnect_client,
    get_user_client,
)
from core.upload_execution import StaleUploadState


class SessionFileLockTests(SimpleTestCase):
    def test_second_owner_times_out_until_first_releases(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "telegram.owner.lock")
            first = SessionFileLock(path, timeout=0.1).acquire()
            try:
                with self.assertRaises(TelegramSessionBusyError):
                    SessionFileLock(path, timeout=0.1).acquire()
            finally:
                first.release()

            second = SessionFileLock(path, timeout=0.1).acquire()
            second.release()


class UserClientOwnershipTests(SimpleTestCase):
    def _run(self, coroutine):
        return asyncio.run(coroutine)

    @patch("core.telegram_utils.SessionFileLock")
    @patch("core.telegram_utils.TelegramClient")
    def test_client_holds_lock_until_disconnect(self, telegram_client, lock_class):
        lock = MagicMock()
        lock.acquire.return_value = lock
        lock_class.return_value = lock
        client = MagicMock()
        client.connect = AsyncMock()
        client.is_user_authorized = AsyncMock(return_value=True)
        client.is_connected.return_value = True
        client.disconnect.return_value = None
        telegram_client.return_value = client

        acquired_client = self._run(get_user_client())
        client.start.assert_not_called()

        lock.acquire.assert_called_once()
        lock.release.assert_not_called()

        self._run(disconnect_client(acquired_client))

        client.disconnect.assert_called_once()
        lock.release.assert_called_once()

    @patch("core.telegram_utils.SessionFileLock")
    @patch("core.telegram_utils.TelegramClient")
    def test_transport_failure_still_closes_the_client_before_unlocking(self, telegram_client, lock_class):
        lock = lock_class.return_value
        lock.acquire.return_value = lock
        client = telegram_client.return_value
        client.connect = AsyncMock()
        client.is_user_authorized = AsyncMock(return_value=True)
        client.is_connected.return_value = False

        async def close():
            lock.release.assert_not_called()

        client.disconnect = AsyncMock(side_effect=close)

        async def scenario():
            acquired_client = await get_user_client()
            await disconnect_client(acquired_client)

        self._run(scenario())
        client.disconnect.assert_awaited_once()
        lock.release.assert_called_once()

    @patch("core.telegram_utils.SessionFileLock")
    @patch("core.telegram_utils.TelegramClient")
    def test_cancelled_disconnect_waits_for_client_cleanup_before_unlocking(self, telegram_client, lock_class):
        lock = lock_class.return_value
        lock.acquire.return_value = lock
        client = telegram_client.return_value
        client.connect = AsyncMock()
        client.is_user_authorized = AsyncMock(return_value=True)

        async def scenario():
            acquired_client = await get_user_client()
            closing = asyncio.Event()
            finish = asyncio.Event()

            async def close():
                closing.set()
                await finish.wait()

            client.disconnect = AsyncMock(side_effect=close)
            cleanup = asyncio.create_task(disconnect_client(acquired_client))
            await closing.wait()
            cleanup.cancel()
            await asyncio.sleep(0)
            lock.release.assert_not_called()
            finish.set()
            with self.assertRaises(asyncio.CancelledError):
                await cleanup

        self._run(scenario())
        client.disconnect.assert_awaited_once()
        lock.release.assert_called_once()

    @patch("core.telegram_utils.SessionFileLock")
    @patch("core.telegram_utils.TelegramClient")
    def test_start_failure_releases_lock(self, telegram_client, lock_class):
        lock = MagicMock()
        lock.acquire.return_value = lock
        lock_class.return_value = lock
        telegram_client.return_value.connect = AsyncMock(side_effect=RuntimeError("login failed"))

        with self.assertRaisesRegex(RuntimeError, "login failed"):
            self._run(get_user_client())

        lock.release.assert_called_once()

    @patch("core.telegram_utils.SessionFileLock")
    @patch("core.telegram_utils.TelegramClient")
    def test_cancelled_start_disconnects_before_releasing_session(self, telegram_client, lock_class):
        lock = lock_class.return_value
        lock.acquire.return_value = lock
        client = telegram_client.return_value
        client.is_connected.return_value = True
        cleanup = []
        client.disconnect.side_effect = lambda: cleanup.append('disconnected')
        lock.release.side_effect = lambda: cleanup.append('released')

        async def scenario():
            started = asyncio.Event()

            async def connect():
                started.set()
                await asyncio.Future()

            client.connect.side_effect = connect
            startup = asyncio.create_task(get_user_client())
            await started.wait()
            startup.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await startup

        self._run(scenario())
        self.assertEqual(cleanup, ['disconnected', 'released'])

    @patch("core.telegram_utils.SessionFileLock")
    @patch("core.telegram_utils.TelegramClient")
    def test_worker_does_not_prompt_or_send_codes_for_an_unapproved_session(self, telegram_client, lock_class):
        lock = lock_class.return_value
        lock.acquire.return_value = lock
        client = telegram_client.return_value
        client.connect = AsyncMock()
        client.is_user_authorized = AsyncMock(return_value=False)
        client.is_connected.return_value = True

        with self.assertRaises(TelegramSessionAuthorizationError):
            self._run(get_user_client())

        client.start.assert_not_called()
        client.disconnect.assert_called_once()
        lock.release.assert_called_once()

    def test_owner_permits_configured_parallel_transfers_on_one_client(self):
        async def scenario():
            owner = TelegramUserSessionOwner(max_transfers=2)
            owner._client = MagicMock()
            owner._semaphore = asyncio.Semaphore(2)
            entered = 0
            peak = 0
            release = asyncio.Event()

            async def transfer(*args, **kwargs):
                nonlocal entered, peak
                entered += 1
                peak = max(peak, entered)
                await release.wait()
                entered -= 1
                return 'file', 'message'

            with patch('core.telegram_utils._upload_file_with_client', side_effect=transfer):
                first = asyncio.create_task(owner._transfer('one', 'one', '1'))
                second = asyncio.create_task(owner._transfer('two', 'two', '2'))
                while entered < 2:
                    await asyncio.sleep(0)
                release.set()
                await asyncio.gather(first, second)
            self.assertIsNone(owner._client)
            return peak

        self.assertEqual(asyncio.run(scenario()), 2)

    @override_settings(TELEGRAM_UPLOAD_PARTS_IN_FLIGHT=1)
    def test_preparing_parts_does_not_publish_a_document(self):
        client = MagicMock()
        client.get_entity = AsyncMock()
        client.upload_file = AsyncMock(side_effect=ConnectionError('transport dropped'))
        client.send_file = AsyncMock()
        before_publish = AsyncMock()

        with self.assertRaises(ConnectionError):
            self._run(_upload_file_with_client(client, 'source', 'file', '-10042', before_publish=before_publish))

        before_publish.assert_not_awaited()
        client.send_file.assert_not_awaited()

    @override_settings(TELEGRAM_UPLOAD_PARTS_IN_FLIGHT=1)
    def test_only_prepared_handle_is_posted_after_the_durable_fence(self):
        client = MagicMock()
        client.get_entity = AsyncMock(return_value='channel')
        client.upload_file = AsyncMock(return_value='provider-handle')
        client.send_file = AsyncMock()

        async def before_publish():
            client.upload_file.assert_awaited_once_with('source', file_name='file')
            client.send_file.assert_not_awaited()

        self._run(_upload_file_with_client(client, 'source', 'file', '-10042', 'operation', before_publish=before_publish))

        client.send_file.assert_awaited_once_with(
            'channel', file='provider-handle', caption='Filename: file\nTeleStore operation:operation', force_document=True,
        )

    @override_settings(TELEGRAM_UPLOAD_PARTS_IN_FLIGHT=1)
    def test_prepared_parts_are_not_posted_if_worker_ownership_expired(self):
        client = MagicMock()
        client.get_entity = AsyncMock()
        client.upload_file = AsyncMock(return_value='provider-handle')
        client.send_file = AsyncMock()
        before_publish = AsyncMock(side_effect=StaleUploadState('attempt fenced'))

        with self.assertRaises(StaleUploadState):
            self._run(_upload_file_with_client(client, 'source', 'file', '-10042', before_publish=before_publish))

        client.upload_file.assert_awaited_once()
        client.send_file.assert_not_awaited()

    @override_settings(TELEGRAM_UPLOAD_PARTS_IN_FLIGHT=3)
    def test_parallel_parts_are_bounded_and_post_waits_for_every_part(self):
        async def scenario(path, parts):
            pending = 0
            peak = 0
            accepted = {}
            first_request = None
            first_batch = asyncio.Event()
            client = AsyncMock()

            async def save_part(request):
                nonlocal pending, peak, first_request
                pending += 1
                peak = max(peak, pending)
                if pending == 3:
                    first_batch.set()
                await first_batch.wait()
                await asyncio.sleep(0)
                pending -= 1
                self.assertEqual(request.file_total_parts, len(parts))
                self.assertEqual(request.bytes, parts[request.file_part])
                self.assertNotIn(request.file_part, accepted)
                if request.file_part == 0:
                    if first_request is None:
                        first_request = request
                        raise ConnectionError('simulated lost part reply')
                    self.assertIs(request, first_request)
                accepted[request.file_part] = request.file_id
                return True

            async def before_publish():
                self.assertEqual(set(accepted), set(range(len(parts))))
                client.send_file.assert_not_awaited()

            client.side_effect = save_part
            await asyncio.wait_for(
                _upload_file_with_client(client, path, 'sample.bin', '-10042', before_publish=before_publish),
                timeout=5,
            )
            self.assertEqual(peak, 3)
            client.upload_file.assert_not_awaited()
            client.send_file.assert_awaited_once()
            handle = client.send_file.await_args.kwargs['file']
            self.assertEqual((handle.parts, handle.name), (len(parts), 'sample.bin'))
            self.assertEqual(set(accepted.values()), {handle.id})

        parts = [bytes([index]) * (512 * 1024) for index in range(20)] + [b'final part']
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'source.bin'
            path.write_bytes(b''.join(parts))
            self._run(scenario(path, parts))

    @override_settings(TELEGRAM_UPLOAD_PARTS_IN_FLIGHT=3)
    def test_interrupted_upload_drains_outstanding_part_writes(self):
        async def scenario(path, interruption, expected_error):
            siblings_ready = asyncio.Event()
            started = []
            stopped = []
            client = AsyncMock()
            before_publish = AsyncMock()

            async def save_part(request):
                started.append(request.file_part)
                if len(started) == 3:
                    siblings_ready.set()
                if interruption == 'rejection' and request.file_part == 0:
                    await siblings_ready.wait()
                    return False
                try:
                    await asyncio.Future()
                finally:
                    stopped.append(request.file_part)

            client.side_effect = save_part
            upload = asyncio.create_task(
                _upload_file_with_client(client, path, 'sample.bin', '-10042', before_publish=before_publish),
            )
            if interruption == 'cancellation':
                await asyncio.wait_for(siblings_ready.wait(), timeout=5)
                upload.cancel()
            with self.assertRaises(expected_error):
                await asyncio.wait_for(upload, timeout=5)
            if interruption == 'rejection':
                self.assertCountEqual(started, [0, 0, 1, 2])
                self.assertCountEqual(stopped, [1, 2])
            elif interruption == 'timeout':
                self.assertCountEqual(started[:3], [0, 1, 2])
                self.assertEqual(max(started.count(index) for index in range(3)), 2)
                self.assertCountEqual(stopped, started)
            else:
                self.assertCountEqual(started, [0, 1, 2])
                self.assertCountEqual(stopped, started)
            before_publish.assert_not_awaited()
            client.send_file.assert_not_awaited()

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'source.bin'
            with path.open('wb') as file:
                file.truncate(11 * 1024**2)
            for interruption, expected_error in (
                ('rejection', ConnectionError),
                ('cancellation', asyncio.CancelledError),
                ('timeout', TimeoutError),
            ):
                timeout = 0.2 if interruption == 'timeout' else 120
                with self.subTest(interruption=interruption), override_settings(TELEGRAM_UPLOAD_PART_TIMEOUT_SECONDS=timeout):
                    self._run(scenario(path, interruption, expected_error))

    @override_settings(TELEGRAM_UPLOAD_PARTS_IN_FLIGHT=3)
    def test_small_telegram_files_keep_telethon_checksum_upload(self):
        client = AsyncMock()
        before_publish = AsyncMock()

        async def prepare(source, *, file_size, file_name):
            self.assertEqual(file_name, 'sample.bin')
            self.assertEqual(file_size, 7)
            self.assertEqual(source.read(), b'payload')
            return 'small-upload-handle'

        client.upload_file.side_effect = prepare
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'source.bin'
            path.write_bytes(b'payload')
            self._run(_upload_file_with_client(client, path, 'sample.bin', '-10042', before_publish=before_publish))

        client.assert_not_awaited()
        before_publish.assert_awaited_once()
        self.assertEqual(client.send_file.await_args.kwargs['file'], 'small-upload-handle')

    @override_settings(TELEGRAM_UPLOAD_PARTS_IN_FLIGHT=4)
    def test_advertised_maximum_uses_exactly_4000_provider_parts(self):
        part = bytes(512 * 1024)
        source = MagicMock()
        source.__enter__.return_value = source
        source.read.side_effect = lambda length: part if length == len(part) else b''
        indices = []

        async def save_part(request):
            self.assertEqual(request.file_total_parts, 4000)
            self.assertEqual(len(request.bytes), len(part))
            indices.append(request.file_part)
            return True

        with patch('core.telegram_utils.open', return_value=source, create=True), patch(
            'core.telegram_utils.os.fstat', return_value=SimpleNamespace(st_size=4000 * len(part)),
        ):
            handle = self._run(_prepare_telegram_upload(save_part, 'source.bin', 'sample.bin'))

        self.assertEqual(handle.parts, 4000)
        self.assertEqual(indices, list(range(4000)))
