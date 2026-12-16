"""
Light tests for download_file workflow in files/views.py
Tests both large file (via user client) and regular file (via bot) download paths
"""
import pytest
from unittest.mock import Mock, patch, MagicMock
from django.test import TestCase, RequestFactory
from django.contrib.auth import get_user_model
from core.models import StoredFile, APIKey, Bot, TelegramChannel, DiningRoom, DiningRoomMember
from files.views import download_file, get_api_key_from_request, view_file

User = get_user_model()

class DownloadFileTestCase(TestCase):
    """Test the download_file view with streaming and timeout"""

    def setUp(self):
        """Set up test fixtures"""
        self.factory = RequestFactory()
        self.user = User.objects.create_user(
            username="testuser@example.com",
            email="testuser@example.com",
            password="testpass123"
        )
        
        # Create API key
        self.api_key = APIKey.objects.create(
            user=self.user,
            key="sk-test1234567890",
            name="Test Key"
        )
        self.raw_api_key = "sk-test1234567890"
        
        # Create bot
        self.bot = Bot.objects.create(
            name="Test Bot",
            token="123456:ABC-DEF",
            username="test_bot",
            is_active=True
        )
        
        # Create Telegram channel
        self.channel = TelegramChannel.objects.create(
            name="Test Channel",
            chat_id="-1001234567890",
            is_active=True
        )
        
        # Create dining room
        self.dining_room = DiningRoom.objects.create(
            name="Test Room",
            current_channel=self.channel
        )
        
        # Assign user to dining room
        DiningRoomMember.objects.create(
            user=self.user,
            dining_room=self.dining_room
        )

    @patch('files.views.build_storage_stream_response')
    def test_range_validator_binds_download_to_staged_digest(self, build):
        from django.http import HttpResponse
        from core.models import UploadJob, StagedObject
        stored = StoredFile.objects.create(file_id='verified', uploader=self.user, channel=self.channel,
                                           original_filename='verified', size_bytes=7)
        job = UploadJob.objects.create(user=self.user, channel=self.channel, stored_file=stored,
                                       size_bytes=7, status=UploadJob.STATUS_SUCCESS)
        job.staged_object = StagedObject.objects.create(upload_job=job, actual_size_bytes=7,
            expected_size_bytes=7, sha256='a' * 64)
        job.save()
        self.client.force_login(self.user)
        url = '/files/download/verified/'
        tag = '"sha256-' + 'a' * 64 + '"'
        response = self.client.get(url, HTTP_RANGE='bytes=7-', HTTP_IF_RANGE=tag)
        self.assertEqual(response.status_code, 416)
        self.assertEqual(response['ETag'], tag)
        build.return_value = HttpResponse(b'content')
        response = self.client.get(url, HTTP_RANGE='bytes=7-', HTTP_IF_RANGE='"different"')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(build.call_args.args[1].partial)
        self.assertEqual(response['ETag'], tag)

    def test_download_file_not_found(self):
        """Test downloading a non-existent file"""
        request = self.factory.get('/files/download/nonexistent/')
        request.user = self.user
        
        response = download_file(request, 'nonexistent')
        
        assert response.status_code == 404
        assert "File not found" in response.content.decode()

    def test_download_small_file_with_streaming(self):
        """Test downloading small file (via bot) with streaming"""
        # Create stored file
        stored_file = StoredFile.objects.create(
            file_id="small_file_123",
            original_filename="test.pdf",
            mime_type="application/pdf",
            size_bytes=1024 * 1024,  # 1 MB
            uploader=self.user,
            bot=self.bot,
            channel=self.channel,
            is_large_file=False
        )
        
        request = self.factory.get(f'/files/download/{stored_file.file_id}/')
        request.user = self.user
        
        # Mock the Telegram download
        mock_response = MagicMock()
        mock_response.ok = True
        mock_response.iter_content = Mock(return_value=[b'chunk1', b'chunk2', b'chunk3'])
        
        with patch('files.views.get_file_from_telegram', return_value='http://telegram.url'):
            with patch('files.views.requests.get', return_value=mock_response) as mock_get:
                response = download_file(request, stored_file.file_id)
        
        # Verify streaming was used
        mock_get.assert_called_once_with('http://telegram.url', stream=True, timeout=300)
        
        # Verify response headers
        assert response.status_code == 200
        assert response['Content-Type'] == 'application/pdf'
        assert 'attachment' in response['Content-Disposition']
        assert 'test.pdf' in response['Content-Disposition']

    def test_bot_download_forwards_single_byte_range(self):
        stored_file = StoredFile.objects.create(
            file_id="small_range",
            original_filename="small.bin",
            mime_type="application/octet-stream",
            size_bytes=100,
            uploader=self.user,
            bot=self.bot,
            channel=self.channel,
            is_large_file=False,
        )
        request = self.factory.get(
            f'/files/download/{stored_file.file_id}/',
            HTTP_RANGE='bytes=10-19',
        )
        request.user = self.user
        mock_response = MagicMock()
        mock_response.ok = True
        mock_response.status_code = 206
        mock_response.headers = {'Content-Range': 'bytes 10-19/100'}
        mock_response.iter_content.return_value = [b'x' * 10]

        with patch('files.views.get_file_from_telegram', return_value='http://telegram.url'):
            with patch('files.views.requests.get', return_value=mock_response) as mock_get:
                response = download_file(request, stored_file.file_id)

        assert response.status_code == 206
        assert response['Content-Range'] == 'bytes 10-19/100'
        assert response['Content-Length'] == '10'
        assert b''.join(response.streaming_content) == b'x' * 10
        mock_get.assert_called_once_with(
            'http://telegram.url',
            headers={'Range': 'bytes=10-19'},
            stream=True,
            timeout=300,
        )

    def test_download_large_file_via_user_client(self):
        """Large user-client downloads are streamed instead of buffered."""
        # Create large stored file
        stored_file = StoredFile.objects.create(
            file_id="large_file_456",
            message_id=12345,
            original_filename="large.mp4",
            mime_type="video/mp4",
            size_bytes=200 * 1024 * 1024,  # 200 MB
            uploader=self.user,
            bot=None,  # Large files don't use bot
            channel=self.channel,
            is_large_file=True
        )
        
        request = self.factory.get(f'/files/download/{stored_file.file_id}/')
        request.user = self.user
        
        with patch(
            'files.views.stream_file_via_user_client',
            return_value=iter([b'large ', b'file ', b'content']),
        ):
            response = download_file(request, stored_file.file_id)
        
        assert response.status_code == 200
        assert response.streaming is True
        assert b''.join(response.streaming_content) == b'large file content'
        assert response['Content-Type'] == 'video/mp4'
        assert response['Content-Length'] == str(stored_file.size_bytes)
        assert response['Accept-Ranges'] == 'bytes'
        assert 'attachment' in response['Content-Disposition']
        assert 'large.mp4' in response['Content-Disposition']

    def test_large_download_supports_single_byte_range(self):
        stored_file = StoredFile.objects.create(
            file_id="large_range_456",
            message_id=12345,
            original_filename="large.bin",
            mime_type="application/octet-stream",
            size_bytes=100,
            uploader=self.user,
            bot=None,
            channel=self.channel,
            is_large_file=True,
        )
        request = self.factory.get(
            f'/files/download/{stored_file.file_id}/',
            HTTP_RANGE='bytes=25-49',
        )
        request.user = self.user

        with patch(
            'files.views.stream_file_via_user_client',
            return_value=iter([b'x' * 25]),
        ) as stream:
            response = download_file(request, stored_file.file_id)

        assert response.status_code == 206
        assert response['Content-Length'] == '25'
        assert response['Content-Range'] == 'bytes 25-49/100'
        assert response['Accept-Ranges'] == 'bytes'
        assert b''.join(response.streaming_content) == b'x' * 25
        stream.assert_called_once_with(12345, self.channel.chat_id, 100, offset=25, length=25)

    def test_large_download_rejects_unsatisfiable_range_without_contacting_telegram(self):
        stored_file = StoredFile.objects.create(
            file_id="large_invalid_range",
            message_id=12345,
            original_filename="large.bin",
            mime_type="application/octet-stream",
            size_bytes=100,
            uploader=self.user,
            bot=None,
            channel=self.channel,
            is_large_file=True,
        )
        request = self.factory.get(
            f'/files/download/{stored_file.file_id}/',
            HTTP_RANGE='bytes=100-200',
        )
        request.user = self.user

        with patch('files.views.stream_file_via_user_client') as stream:
            response = download_file(request, stored_file.file_id)

        assert response.status_code == 416
        assert response['Content-Range'] == 'bytes */100'
        stream.assert_not_called()

    def test_large_file_view_is_also_streamed(self):
        stored_file = StoredFile.objects.create(
            file_id="large_view",
            message_id=12345,
            original_filename="notes.txt",
            mime_type="text/plain",
            size_bytes=10,
            uploader=self.user,
            bot=None,
            channel=self.channel,
            is_large_file=True,
        )
        request = self.factory.get(f'/files/view/{stored_file.file_id}/')
        request.user = self.user

        with patch(
            'files.views.stream_file_via_user_client',
            return_value=iter([b'01234', b'56789']),
        ):
            response = view_file(request, stored_file.file_id)

        assert response.streaming is True
        assert response['Content-Length'] == '10'
        assert b''.join(response.streaming_content) == b'0123456789'

    def test_download_with_api_key_permission_denied(self):
        """Test that API key user can't download files from other users"""
        # Create a different user
        other_user = User.objects.create_user(
            username="otheruser@example.com",
            email="otheruser@example.com",
            password="testpass123"
        )
        
        other_api_key = APIKey.objects.create(
            user=other_user,
            key="sk-other1234567890",
            name="Other Key"
        )
        
        # Create file owned by first user
        stored_file = StoredFile.objects.create(
            file_id="restricted_file_789",
            original_filename="secret.pdf",
            mime_type="application/pdf",
            size_bytes=1024,
            uploader=self.user,
            bot=self.bot,
            channel=self.channel,
            is_large_file=False
        )
        
        # Request with wrong API key
        request = self.factory.get(f'/files/download/{stored_file.file_id}/')
        request.user = other_user
        
        with patch('files.views.get_api_key_from_request', return_value=other_api_key):
            response = download_file(request, stored_file.file_id)
        
        assert response.status_code == 403
        assert b"permission" in response.content.lower()

    def test_download_telegram_error_handling(self):
        """Test error handling when Telegram returns non-200"""
        stored_file = StoredFile.objects.create(
            file_id="error_file_999",
            original_filename="broken.pdf",
            mime_type="application/pdf",
            size_bytes=1024,
            uploader=self.user,
            bot=self.bot,
            channel=self.channel,
            is_large_file=False
        )
        
        request = self.factory.get(f'/files/download/{stored_file.file_id}/')
        request.user = self.user
        
        # Mock failed Telegram response
        mock_response = MagicMock()
        mock_response.ok = False
        mock_response.text = "Telegram API error"
        
        with patch('files.views.get_file_from_telegram', return_value='http://telegram.url'):
            with patch('files.views.requests.get', return_value=mock_response):
                response = download_file(request, stored_file.file_id)
        
        assert response.status_code == 500
        assert b"Unable to download file" in response.content
        mock_response.close.assert_called_once()

    def test_download_request_has_timeout(self):
        """Test that requests.get is called with explicit 300s timeout"""
        stored_file = StoredFile.objects.create(
            file_id="timeout_test_111",
            original_filename="test.zip",
            mime_type="application/zip",
            size_bytes=5 * 1024 * 1024,
            uploader=self.user,
            bot=self.bot,
            channel=self.channel,
            is_large_file=False
        )
        
        request = self.factory.get(f'/files/download/{stored_file.file_id}/')
        request.user = self.user
        
        mock_response = MagicMock()
        mock_response.ok = True
        mock_response.iter_content = Mock(return_value=[b'chunk'])
        
        with patch('files.views.get_file_from_telegram', return_value='http://telegram.url'):
            with patch('files.views.requests.get', return_value=mock_response) as mock_get:
                response = download_file(request, stored_file.file_id)
        
        # Verify timeout was set to 300 seconds (5 minutes)
        call_args = mock_get.call_args
        assert call_args[1]['timeout'] == 300, "Timeout should be 300 seconds"


class GetApiKeyFromRequestTestCase(TestCase):
    """Test API key extraction from request headers"""
    
    def setUp(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_user(
            username="apitest@example.com",
            password="testpass"
        )
        self.api_key = APIKey.objects.create(
            user=self.user,
            key="sk-apikey123456",
            name="Test API Key"
        )
    
    def test_extract_valid_api_key(self):
        """Test extracting a valid API key from header"""
        request = self.factory.get('/', HTTP_X_API_KEY='sk-apikey123456')
        
        result = get_api_key_from_request(request)
        
        assert result is not None
        assert result.last_four == '3456'
        assert result.user == self.user
    
    def test_extract_missing_api_key(self):
        """Test when API key header is missing"""
        request = self.factory.get('/')
        
        result = get_api_key_from_request(request)
        
        assert result is None
    
    def test_extract_invalid_api_key(self):
        """Test when API key doesn't exist in database"""
        request = self.factory.get('/', HTTP_X_API_KEY='sk-invalid')
        
        result = get_api_key_from_request(request)
        
        assert result is None

