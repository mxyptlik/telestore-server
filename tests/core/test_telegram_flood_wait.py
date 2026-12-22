"""FloodWait handling while sending large-file parts (mocked Telegram; no network)."""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from telethon.errors import FloodWaitError

from core.telegram_utils import _prepare_telegram_upload

PART = 512 * 1024


def _source(parts):
    data = bytes(PART)
    remaining = [parts]
    source = MagicMock()
    source.__enter__.return_value = source

    def read(length):
        if length == PART and remaining[0] > 0:
            remaining[0] -= 1
            return data
        return b''

    source.read.side_effect = read
    return source


@override_settings(TELEGRAM_UPLOAD_PARTS_IN_FLIGHT=4, TELEGRAM_FLOOD_WAIT_MAX_SECONDS=5, TELEGRAM_FLOOD_WAIT_MAX_EVENTS=3)
class FloodWaitPartUploadTests(SimpleTestCase):
    def run_upload(self, save_part, parts=40):
        with patch('core.telegram_utils.open', return_value=_source(parts), create=True), patch(
            'core.telegram_utils.os.fstat', return_value=SimpleNamespace(st_size=parts * PART),
        ), patch('core.telegram_utils.random.random', return_value=0.0):
            return asyncio.run(_prepare_telegram_upload(save_part, 'source.bin', 'sample.bin'))

    def test_defaults_are_documented_values(self):
        self.assertEqual(settings.TELEGRAM_SESSION_TRANSFER_CONCURRENCY, 2)

    def test_short_flood_wait_pauses_every_worker_then_resends_the_part(self):
        calls = []
        flood = {}

        async def save_part(request):
            now = asyncio.get_running_loop().time()
            calls.append((request.file_part, now))
            if request.file_part == 10 and 'at' not in flood:
                flood['at'] = now
                raise FloodWaitError(request=None, capture=1)
            await asyncio.sleep(0)
            return True

        handle = self.run_upload(save_part)
        self.assertEqual(handle.parts, 40)
        sent = [part for part, _ in calls]
        self.assertEqual(sorted(set(sent)), list(range(40)))
        self.assertEqual(sent.count(10), 2)
        # Nothing new starts during the requested wait: every later request waits it out.
        later = [at for part, at in calls if at > flood['at']]
        self.assertTrue(later)
        self.assertTrue(all(at >= flood['at'] + 0.95 for at in later))

    def test_long_flood_wait_is_raised_for_the_job_retry_policy(self):
        async def save_part(request):
            if request.file_part == 3:
                raise FloodWaitError(request=None, capture=600)
            return True

        with self.assertRaises(FloodWaitError) as raised:
            self.run_upload(save_part)
        self.assertEqual(raised.exception.seconds, 600)

    def test_repeated_flood_waits_are_bounded(self):
        attempts = []

        async def save_part(request):
            attempts.append(request.file_part)
            raise FloodWaitError(request=None, capture=0)

        with self.assertRaises(FloodWaitError):
            self.run_upload(save_part, parts=21)
        # max_events (3) waits are absorbed; the fourth is raised. Up to one
        # request per worker (4) may already be in flight when that happens.
        self.assertGreaterEqual(len(attempts), 4)
        self.assertLessEqual(len(attempts), 3 + 4)

    def test_connection_errors_still_retry_once(self):
        failures = {}

        async def save_part(request):
            if failures.get(request.file_part, 0) < 1 and request.file_part in {2, 7}:
                failures[request.file_part] = failures.get(request.file_part, 0) + 1
                raise ConnectionError('reset')
            return True

        self.assertEqual(self.run_upload(save_part, parts=21).parts, 21)
        self.assertEqual(failures, {2: 1, 7: 1})
