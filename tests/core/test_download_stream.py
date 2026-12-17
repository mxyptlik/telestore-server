import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase, override_settings

from core.telegram_utils import TelegramDownloadStream, stream_file_via_user_client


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

    def test_queued_cancellation_does_not_interrupt_producer_disconnect(self):
        client = FakeDownloadClient([])
        stream = TelegramDownloadStream(7, '123', 8)

        async def closing_at_eof():
            # Schedule cancellation without yielding the producer's loop before cleanup starts.
            stream.close()
            yield b''

        with patch.object(client, 'iter_download', return_value=closing_at_eof()), patch(
            'core.telegram_utils.get_user_client', new=AsyncMock(return_value=client),
        ), patch('threading.excepthook') as unhandled:
            stream.start()
            stream._thread.join(timeout=2)
            self.assertFalse(stream._thread.is_alive())
            unhandled.assert_not_called()

        self.assertTrue(client.disconnected.is_set())

    @override_settings(TELEGRAM_DOWNLOAD_IDLE_TIMEOUT_SECONDS=0.2)
    def test_provider_stall_after_first_chunk_cancels_and_disconnects(self):
        client = FakeDownloadClient([])

        async def stalled():
            yield b'abcd'
            await asyncio.Future()

        with patch.object(client, 'iter_download', return_value=stalled()), patch(
            'core.telegram_utils.get_user_client', new=AsyncMock(return_value=client),
        ):
            stream = stream_file_via_user_client(7, '123', 8, chunk_size=4)
            try:
                self.assertEqual(next(stream), b'abcd')
                with self.assertRaisesRegex(TimeoutError, 'stopped delivering download data'):
                    next(stream)
            finally:
                stream.close()

        self.assertTrue(client.disconnected.wait(2))

    def test_provider_eof_before_declared_length_fails_the_stream(self):
        client = FakeDownloadClient([b'abcd'])
        with patch('core.telegram_utils.get_user_client', new=AsyncMock(return_value=client)):
            stream = stream_file_via_user_client(7, '123', 8, chunk_size=4)
            try:
                self.assertEqual(next(stream), b'abcd')
                with self.assertRaisesRegex(RuntimeError, 'interrupted the download') as failure:
                    next(stream)
                self.assertIsInstance(failure.exception.__cause__, OSError)
            finally:
                stream.close()

    def test_close_unblocks_a_reader_waiting_on_an_empty_queue(self):
        client = FakeDownloadClient([])
        reading = threading.Event()
        completion = []

        async def blocked():
            await asyncio.Future()
            yield b'abcd'

        with patch.object(client, 'iter_download', return_value=blocked()), patch(
            'core.telegram_utils.get_user_client', new=AsyncMock(return_value=client),
        ):
            stream = stream_file_via_user_client(7, '123', 4, chunk_size=4)

            def read():
                reading.set()
                completion.append(next(stream, None))

            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            self.assertTrue(reading.wait(2))
            stream.close()
            reader.join(timeout=2)

        self.assertFalse(reader.is_alive())
        self.assertEqual(completion, [None])
        self.assertTrue(client.disconnected.wait(2))

    def test_disconnect_failure_still_completes_an_intact_download(self):
        client = FakeDownloadClient([b'abcd'])
        client.disconnect = AsyncMock(side_effect=ConnectionError('cleanup failed'))
        with patch('core.telegram_utils.get_user_client', new=AsyncMock(return_value=client)):
            stream = stream_file_via_user_client(7, '123', 4, chunk_size=4)
            try:
                self.assertEqual(b''.join(stream), b'abcd')
            finally:
                stream.close()
        client.disconnect.assert_awaited_once()
