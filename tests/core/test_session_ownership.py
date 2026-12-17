import asyncio
import os
import tempfile
from unittest.mock import AsyncMock, MagicMock, patch

from django.test import SimpleTestCase

from core.telegram_utils import (
    SessionFileLock,
    TelegramUserSessionOwner,
    TelegramSessionBusyError,
    TelegramSessionAuthorizationError,
    _upload_file_with_client,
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
