"""Downloads survive a connection to Telegram that is dropped before any reply.

Seen on the first hosted copy (2026-12-26): 2 of 98 downloads answered HTTP 500 because
Telegram's side reset the connection during the TLS handshake, and nothing was logged.
The server here is a local socket that resets its first connections; Telegram is never called.
"""
import socket
import struct
import sys
import threading
from unittest.mock import patch

import pytest
import requests
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from core import telegram_utils
from core.models import Bot, StoredFile, TelegramChannel
from files.views import download_file, view_file

TOKEN = '123456:SECRET-bot-token-that-must-not-be-logged'
BODY = b'the file as stored'


class DroppingServer:
    """A tiny Bot API that resets the connections whose number is in ``drop``."""

    def __init__(self, drop):
        self.drop, self.seen = set(drop), 0
        self.socket = socket.create_server(('127.0.0.1', 0))
        self.url = 'http://127.0.0.1:%d' % self.socket.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                peer, _ = self.socket.accept()
            except OSError:
                return
            self.seen += 1
            if self.seen in self.drop:
                # Closing with a zero linger sends RST, as in the captured failures.
                peer.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                struct.pack('hh' if sys.platform == 'win32' else 'ii', 1, 0))
                peer.close()
                continue
            request = b''
            while b'\r\n\r\n' not in request:
                request += peer.recv(4096)
            body = b'{"ok": true, "result": {"file_path": "documents/f.bin"}}' if b'/getFile' in request else BODY
            peer.sendall(b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
            peer.close()


class DroppedConnectionTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username='a@example.invalid', email='a@example.invalid')
        self.stored = StoredFile.objects.create(
            file_id='dropped', original_filename='private name.bin', size_bytes=len(BODY), uploader=user,
            mime_type='application/octet-stream', bot=Bot.objects.create(name='b', username='b', token=TOKEN),
            channel=TelegramChannel.objects.create(name='c', chat_id='-1001'))
        pauses = patch.object(telegram_utils, 'TELEGRAM_READ_RETRY_DELAYS', (0.01, 0.01), create=True)
        pauses.start()
        self.addCleanup(pauses.stop)

    def telegram(self, *drop):
        server = DroppingServer(drop)
        self.addCleanup(server.socket.close)
        return server

    def fetch(self, view, server):
        request = RequestFactory().get('/')
        request.user = self.stored.uploader
        with self.settings(TELEGRAM_BOT_API_BASE_URL=server.url):
            return view(request, self.stored.file_id)

    @pytest.mark.invariant('INV-DLD-005')
    def test_a_dropped_connection_does_not_fail_the_download(self):
        # Connection 1 asks where the file is (the first failure); a later one fetches it (the second).
        for view in (download_file, view_file):
            for drop in ((1,), (2,), (1, 2), (1, 3), (2, 3)):
                with self.subTest(view=view.__name__, drop=drop):
                    response = self.fetch(view, self.telegram(*drop))
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(b''.join(response.streaming_content), BODY)

    @pytest.mark.invariant('INV-DLD-005')
    def test_a_lasting_failure_stops_and_is_logged_without_secrets(self):
        for view in (download_file, view_file):
            with self.subTest(view=view.__name__), self.assertLogs(level='DEBUG') as logs:
                server = self.telegram(*range(1, 50))
                response = self.fetch(view, server)
                self.assertEqual(response.status_code, 500)
                self.assertEqual(server.seen, 3)
            ours = [r.getMessage() for r in logs.records if r.name in ('files.views', 'core.telegram_utils')]
            self.assertTrue(any(f'file={self.stored.pk} ' in line and 'ConnectionError' in line for line in ours), ours)
            self.assertFalse([line for line in ours if TOKEN in line or 'private name' in line])

    def test_a_slow_answer_is_not_repeated(self):
        with patch.object(telegram_utils.requests, 'get', side_effect=requests.ConnectTimeout('slow')) as get:
            with self.assertRaises(requests.ConnectTimeout):
                telegram_utils.telegram_get('http://example.invalid')
        self.assertEqual(get.call_count, 1)
