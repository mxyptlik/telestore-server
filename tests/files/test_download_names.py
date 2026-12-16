from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from django.utils.http import content_disposition_header

from files.downloads import parse_byte_range
from files.views import build_storage_stream_response


class DownloadDisplayNameTests(SimpleTestCase):
    @patch('files.views.stream_file_via_user_client', return_value=iter([b'abc']))
    def test_display_names_are_encoded_by_django(self, stream):
        for display_name in ['new name.txt', 'a "quoted" name.txt', 'résumé.txt', 'line\r\nInjected: x']:
            file = SimpleNamespace(is_large_file=True, bot=None, original_filename='original.txt',
                display_name=display_name, mime_type='text/plain', size_bytes=3,
                channel=SimpleNamespace(chat_id='-1000'), message_id=3)
            response = build_storage_stream_response(file, parse_byte_range(None, 3), True, 300)
            self.assertEqual(response['Content-Disposition'], content_disposition_header(True, display_name))
            self.assertNotIn('\r', response['Content-Disposition'])
            self.assertNotIn('\n', response['Content-Disposition'])
            response.close()

    @patch('files.views.stream_file_via_user_client', return_value=iter([b'abc']))
    def test_existing_files_keep_original_download_name(self, stream):
        file = SimpleNamespace(is_large_file=True, bot=None, original_filename='original.txt',
            display_name='', mime_type='text/plain', size_bytes=3,
            channel=SimpleNamespace(chat_id='-1000'), message_id=3)
        response = build_storage_stream_response(file, parse_byte_range(None, 3), True, 300)
        self.assertEqual(response['Content-Disposition'], 'attachment; filename="original.txt"')
        response.close()
