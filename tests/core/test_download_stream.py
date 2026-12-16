import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase, override_settings

from core.telegram_utils import stream_file_via_user_client


class FakeDownloadClient:
    def __init__(self, chunks, message=True):
        self.chunks = chunks
        self.message = message
        self.iter_kwargs = None
        self.disconnected = threading.Event()

    async def get_entity(self, channel_id):
        return channel_id

    async def get_messages(self, channel, ids):
        if not self.message:
            return None
        return SimpleNamespace(media=object())

    def iter_download(self, media, **kwargs):
        self.iter_kwargs = kwargs

        async def generate():
            for chunk in self.chunks:
                await asyncio.sleep(0)
                yield chunk

        return generate()

    def is_connected(self):
        return True

    async def disconnect(self):
        self.disconnected.set()


@override_settings(TELEGRAM_DOWNLOAD_START_TIMEOUT=1)
class TelegramDownloadStreamTests(SimpleTestCase):
    def test_startup_timeout_cancels_blocked_provider(self):
        cancelled = threading.Event()

        async def blocked_client():
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        with patch('core.telegram_utils.get_user_client', side_effect=blocked_client):
            with patch('core.telegram_utils.DOWNLOAD_START_TIMEOUT', 0.25):
                with self.assertRaises(TimeoutError):
                    stream_file_via_user_client(message_id=7, chat_id='123', file_size=8)
        self.assertTrue(cancelled.is_set())

    def test_stream_yields_bounded_chunks_and_clips_requested_length(self):
        client = FakeDownloadClient([b'abcd', b'efgh'])
        with patch('core.telegram_utils.get_user_client', new=AsyncMock(return_value=client)):
            stream = stream_file_via_user_client(
                message_id=7,
                chat_id='123',
                file_size=8,
                offset=2,
                length=5,
                chunk_size=4,
            )
            content = b''.join(stream)

        self.assertEqual(content, b'abcde')
        self.assertEqual(client.iter_kwargs['offset'], 2)
        self.assertEqual(client.iter_kwargs['request_size'], 4)
        self.assertTrue(client.disconnected.wait(1))

    def test_missing_media_fails_before_response_stream_starts(self):
        client = FakeDownloadClient([], message=False)
        with patch('core.telegram_utils.get_user_client', new=AsyncMock(return_value=client)):
            with self.assertRaisesRegex(ValueError, 'not found or has no media'):
                stream_file_via_user_client(7, '123', 8)

        self.assertTrue(client.disconnected.wait(1))

    def test_closing_stream_cancels_producer_and_disconnects(self):
        client = FakeDownloadClient([b'x' * 4 for _ in range(1000)])
        with patch('core.telegram_utils.get_user_client', new=AsyncMock(return_value=client)):
            stream = stream_file_via_user_client(7, '123', 4000, chunk_size=4)
            self.assertEqual(next(stream), b'x' * 4)
            stream.close()

        self.assertTrue(client.disconnected.wait(2))
