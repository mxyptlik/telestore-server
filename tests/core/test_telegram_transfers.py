from django.test import TestCase, override_settings
from unittest.mock import AsyncMock, MagicMock, patch, call
import asyncio
import tempfile
import os
from types import SimpleNamespace
from core.telegram_utils import (
    upload_file_via_user_client,
    upload_file_via_user_client_async,
    ChatNotFoundError
)


class TelegramRoomProvisionTests(TestCase):
    def test_reuses_provider_channel_after_lost_creation_response(self):
        from core.telegram_utils import create_telegram_channel_async
        from telethon.tl.functions.messages import ExportChatInviteRequest

        channel = SimpleNamespace(id=123, creator=True)
        name = 'TeleStore-provision-primary'

        async def dialogs():
            yield SimpleNamespace(is_channel=True, name=name, entity=channel)

        client = AsyncMock(return_value=SimpleNamespace(link='private-invite'))
        client.iter_dialogs = dialogs
        client.is_connected = MagicMock(return_value=True)
        with patch('core.telegram_utils.get_user_client', return_value=client):
            result = asyncio.run(create_telegram_channel_async(name, reconcile=True))
        self.assertEqual(result, ('123', 'private-invite'))
        client.assert_awaited_once()
        self.assertIsInstance(client.await_args.args[0], ExportChatInviteRequest)


class TelegramReconciliationTests(TestCase):
    def test_requires_one_exact_document_and_returns_its_size(self):
        from core.telegram_utils import find_message_by_operation_token_async

        operation_id = '11111111-2222-3333-4444-555555555555'
        marker = f'TeleStore operation:{operation_id}'
        document = SimpleNamespace(id=111, size=123)
        exact = SimpleNamespace(id=42, message=f'Filename: report.pdf\n{marker}',
                                media=SimpleNamespace(document=document))
        unrelated = SimpleNamespace(id=43, message=marker + ' (archived)',
                                    media=SimpleNamespace(document=document))
        client = SimpleNamespace(get_entity=AsyncMock(return_value='channel'))

        async def scan(messages):
            async def iterate(*args, **kwargs):
                for message in messages:
                    yield message
            client.iter_messages = iterate
            with patch('core.telegram_utils.get_user_client', return_value=client), \
                 patch('core.telegram_utils.disconnect_client', new_callable=AsyncMock) as disconnect:
                result = await find_message_by_operation_token_async(-1007, operation_id)
                disconnect.assert_awaited_once_with(client)
                return result

        self.assertIsNone(asyncio.run(scan([unrelated])))
        self.assertEqual(asyncio.run(scan([unrelated, exact])), {
            'message_id': 42, 'file_id': '111', 'transport': 'user_client_reconciled',
            'operation_id': operation_id, 'size_bytes': 123,
        })
        self.assertIsNone(asyncio.run(scan([exact, SimpleNamespace(id=44, message=marker, media=exact.media)])))


class TelegramBotApiUrlTests(TestCase):
    @override_settings(TELEGRAM_BOT_API_BASE_URL='http://127.0.0.1:8081/')
    def test_local_gateway_url_uses_configured_base(self):
        from core.telegram_utils import telegram_bot_api_url

        self.assertEqual(
            telegram_bot_api_url('123:token', 'sendDocument'),
            'http://127.0.0.1:8081/bot123:token/sendDocument',
        )

    @override_settings(TELEGRAM_LOCAL_BOT_API_ENABLED=True, TELEGRAM_LOCAL_BOT_API_USE_FILE_URI=True)
    @patch('core.telegram_utils.requests.post')
    def test_local_gateway_upload_passes_a_file_uri(self, post):
        from core.telegram_utils import upload_file_to_telegram

        post.return_value.ok = True
        post.return_value.json.return_value = {
            'ok': True,
            'result': {'document': {'file_id': 'local-file'}, 'message_id': 7},
        }
        from core.models import Bot
        Bot.objects.create(name='local', token='123:token', username='localbot')
        with tempfile.NamedTemporaryFile(suffix='.txt') as source:
            source.write(b'local gateway content')
            source.flush()
            upload_file_to_telegram(source.name, 'text/plain', '123:token', '-1007')

        self.assertTrue(post.call_args.kwargs['data']['document'].startswith('file:'))
        self.assertNotIn('files', post.call_args.kwargs)


    @patch('core.telegram_utils.httpx.post')
    def test_lost_send_acknowledgement_never_retries_a_second_bot(self, post):
        import httpx
        from core.models import Bot
        from core.telegram_utils import TelegramSendOutcomeUnknown, upload_file_with_bot_pool

        for number in range(2):
            Bot.objects.create(name=f'b{number}', username=f'b{number}', token=f'{number}:secret')
        post.side_effect = httpx.ReadTimeout('lost acknowledgement')
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'input')
            with open(path, 'wb') as source:
                source.write(b'bytes')
            with patch('core.telegram_utils.ensure_bot_ready_for_channel'), self.assertRaises(TelegramSendOutcomeUnknown):
                upload_file_with_bot_pool(path, 'text/plain', '-1007')
        self.assertEqual(post.call_count, 1)


class UploadFileViaUserClientSyncTests(TestCase):
    """Tests for the synchronous upload_file_via_user_client wrapper function."""

    def setUp(self):
        """Create a temporary test file."""
        self.temp_file = tempfile.NamedTemporaryFile(delete=False, suffix='.txt')
        self.temp_file.write(b'Test file content for upload')
        self.temp_file.close()
        self.file_path = self.temp_file.name
        self.filename = 'test_file.txt'
        self.chat_id = '12345'

    def tearDown(self):
        """Clean up temporary file."""
        if os.path.exists(self.file_path):
            os.unlink(self.file_path)

    @patch('core.telegram_utils.upload_file_via_user_client_async')
    def test_sync_wrapper_returns_tuple_of_strings(self, mock_async_func):
        """Test that sync wrapper returns (file_id, message_id) as a tuple of strings."""
        # Mock the async function to return expected values
        async def fake_async(*args, **kwargs):
            return '987654321', '123456789'

        mock_async_func.side_effect = fake_async

        result = upload_file_via_user_client(
            self.file_path, self.filename, self.chat_id
        )

        # Verify return type and values
        self.assertIsInstance(result, tuple, "Result should be a tuple")
        self.assertEqual(len(result), 2, "Result should have 2 elements")
        
        file_id, message_id = result
        self.assertIsInstance(file_id, str, "file_id should be a string")
        self.assertIsInstance(message_id, str, "message_id should be a string")
        self.assertEqual(file_id, '987654321')
        self.assertEqual(message_id, '123456789')

    @patch('core.telegram_utils.upload_file_via_user_client_async')
    def test_sync_wrapper_unpacks_async_result_correctly(self, mock_async_func):
        """Test that sync wrapper correctly unpacks the async function's return value."""
        expected_file_id = '111222333'
        expected_message_id = '444555666'

        async def fake_async(*args, **kwargs):
            return expected_file_id, expected_message_id

        mock_async_func.side_effect = fake_async

        file_id, message_id = upload_file_via_user_client(
            self.file_path, self.filename, self.chat_id
        )

        self.assertEqual(file_id, expected_file_id)
        self.assertEqual(message_id, expected_message_id)

    @patch('core.telegram_utils.upload_file_via_user_client_async')
    def test_sync_wrapper_passes_arguments_to_async_function(self, mock_async_func):
        """Test that sync wrapper passes all arguments to the async function."""
        async def fake_async(*args, **kwargs):
            return 'file_id', 'message_id'

        mock_async_func.side_effect = fake_async

        upload_file_via_user_client(
            self.file_path, self.filename, self.chat_id
        )

        # Verify the async function was called with correct arguments
        mock_async_func.assert_called_once_with(
            self.file_path, self.filename, self.chat_id
        )

    @patch('core.telegram_utils.upload_file_via_user_client_async')
    def test_sync_wrapper_propagates_exceptions(self, mock_async_func):
        """Test that sync wrapper propagates exceptions from async function."""
        async def fake_async_error(*args, **kwargs):
            raise ChatNotFoundError("Channel 12345 not found")

        mock_async_func.side_effect = fake_async_error

        with self.assertRaises(ChatNotFoundError) as context:
            upload_file_via_user_client(
                self.file_path, self.filename, self.chat_id
            )

        self.assertIn("Channel 12345 not found", str(context.exception))

    @patch('core.telegram_utils.upload_file_via_user_client_async')
    def test_sync_wrapper_propagates_general_exceptions(self, mock_async_func):
        """Test that sync wrapper propagates general exception messages."""
        async def fake_async_error(*args, **kwargs):
            raise Exception("Telegram API error: rate limit exceeded")

        mock_async_func.side_effect = fake_async_error

        with self.assertRaises(Exception) as context:
            upload_file_via_user_client(
                self.file_path, self.filename, self.chat_id
            )

        self.assertIn("rate limit exceeded", str(context.exception))


class UploadFileViaUserClientAsyncTests(TestCase):
    """Tests for the asynchronous upload_file_via_user_client_async function."""

    def setUp(self):
        """Create a temporary test file."""
        self.temp_file = tempfile.NamedTemporaryFile(delete=False, suffix='.txt')
        self.temp_file.write(b'Test file content for upload')
        self.temp_file.close()
        self.file_path = self.temp_file.name
        self.filename = 'test_file.txt'
        self.chat_id = '12345'

    def tearDown(self):
        """Clean up temporary file."""
        if os.path.exists(self.file_path):
            os.unlink(self.file_path)

    def _run_async(self, coro):
        """Helper to run async code in sync test."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    @patch('core.telegram_utils.get_user_client')
    def test_async_function_returns_tuple_of_strings(self, mock_get_client_func):
        """Test that async function returns (file_id, message_id) as strings."""
        # Create mock client
        mock_client = AsyncMock()
        mock_get_client_func.return_value = mock_client

        # Mock the message object returned by send_file
        mock_message = MagicMock()
        mock_message.media.document.id = 123456789
        mock_message.id = 987654321
        mock_client.send_file.return_value = mock_message
        mock_client.get_entity.return_value = MagicMock()

        # Run the async function
        result = self._run_async(
            upload_file_via_user_client_async(
                self.file_path, self.filename, self.chat_id
            )
        )

        # Verify response
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 2)
        file_id, message_id = result
        self.assertEqual(file_id, '123456789', "file_id should be string representation of message.media.document.id")
        self.assertEqual(message_id, '987654321', "message_id should be string representation of message.id")
        self.assertIsInstance(file_id, str)
        self.assertIsInstance(message_id, str)

    @patch('core.telegram_utils.get_user_client')
    def test_async_function_disconnects_client_on_success(self, mock_get_client_func):
        """Test that client is disconnected after successful upload."""
        mock_client = AsyncMock()
        mock_get_client_func.return_value = mock_client
        
        mock_message = MagicMock()
        mock_message.media.document.id = 111
        mock_message.id = 222
        mock_client.send_file.return_value = mock_message
        mock_client.get_entity.return_value = MagicMock()

        self._run_async(
            upload_file_via_user_client_async(
                self.file_path, self.filename, self.chat_id
            )
        )

        mock_client.disconnect.assert_called_once()

    @patch('core.telegram_utils.get_user_client')
    def test_async_function_disconnects_on_chat_not_found(self, mock_get_client_func):
        """Test that client is disconnected when channel is not found."""
        mock_client = AsyncMock()
        mock_get_client_func.return_value = mock_client
        mock_client.get_entity.side_effect = ValueError("Entity not found")
        mock_client.get_dialogs.return_value = []

        with self.assertRaises(ChatNotFoundError):
            self._run_async(
                upload_file_via_user_client_async(
                    self.file_path, self.filename, self.chat_id
                )
            )

        mock_client.disconnect.assert_called_once()

    @patch('core.telegram_utils.get_user_client')
    def test_async_function_wraps_general_exceptions(self, mock_get_client_func):
        """Test that general exceptions are wrapped with context."""
        mock_client = AsyncMock()
        mock_get_client_func.return_value = mock_client
        mock_client.get_entity.side_effect = RuntimeError("API Error")

        with self.assertRaises(Exception) as context:
            self._run_async(
                upload_file_via_user_client_async(
                    self.file_path, self.filename, self.chat_id
                )
            )

        self.assertIn('Failed to upload file via user client', str(context.exception))
        mock_client.disconnect.assert_called_once()

    @patch('core.telegram_utils.get_user_client')
    def test_async_function_handles_negative_chat_id_format(self, mock_get_client_func):
        """Test that function correctly handles chat IDs with -100 prefix."""
        mock_client = AsyncMock()
        mock_get_client_func.return_value = mock_client
        
        mock_message = MagicMock()
        mock_message.media.document.id = 555
        mock_message.id = 666
        mock_client.send_file.return_value = mock_message
        mock_client.get_entity.return_value = MagicMock()

        # Test with -100 prefix (common Telegram format for channels)
        result = self._run_async(
            upload_file_via_user_client_async(
                self.file_path, self.filename, '-10012345'
            )
        )

        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 2)
        # Verify that get_entity was called
        mock_client.get_entity.assert_called_once()

    @patch('core.telegram_utils.get_user_client')
    def test_async_function_calls_send_file_with_correct_params(self, mock_get_client_func):
        """Test that send_file is called with correct parameters."""
        mock_client = AsyncMock()
        mock_get_client_func.return_value = mock_client
        
        mock_message = MagicMock()
        mock_message.media.document.id = 111
        mock_message.id = 222
        mock_client.send_file.return_value = mock_message
        
        mock_channel = MagicMock()
        mock_client.get_entity.return_value = mock_channel

        self._run_async(
            upload_file_via_user_client_async(
                self.file_path, self.filename, self.chat_id
            )
        )

        # Verify send_file was called with correct parameters
        mock_client.send_file.assert_called_once()
        call_args = mock_client.send_file.call_args
        self.assertEqual(call_args[0][0], mock_channel)  # First positional arg is channel
        self.assertEqual(call_args[1]['file'], self.file_path)
        self.assertIn(self.filename, call_args[1]['caption'])
        self.assertTrue(call_args[1]['force_document'])
