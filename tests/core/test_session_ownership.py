import asyncio
import os
import tempfile
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from core.telegram_utils import (
    SessionFileLock,
    TelegramUserSessionOwner,
    TelegramSessionBusyError,
    disconnect_client,
    get_user_client,
)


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
        client.start.return_value = None
        client.is_connected.return_value = True
        client.disconnect.return_value = None
        telegram_client.return_value = client

        acquired_client = self._run(get_user_client())

        lock.acquire.assert_called_once()
        lock.release.assert_not_called()

        self._run(disconnect_client(acquired_client))

        client.disconnect.assert_called_once()
        lock.release.assert_called_once()

    @patch("core.telegram_utils.SessionFileLock")
    @patch("core.telegram_utils.TelegramClient")
    def test_start_failure_releases_lock(self, telegram_client, lock_class):
        lock = MagicMock()
        lock.acquire.return_value = lock
        lock_class.return_value = lock
        telegram_client.return_value.start.side_effect = RuntimeError("login failed")

        with self.assertRaisesRegex(RuntimeError, "login failed"):
            self._run(get_user_client())

        lock.release.assert_called_once()

    def test_owner_permits_configured_parallel_transfers_on_one_client(self):
        async def scenario():
            owner = TelegramUserSessionOwner(max_transfers=2)
            owner._client = MagicMock()
            owner._semaphore = asyncio.Semaphore(2)
            entered = 0
            peak = 0
            release = asyncio.Event()

            async def transfer(*args):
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
