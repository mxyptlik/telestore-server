"""The real SDK talking to the real Django views (no network, no Telegram)."""
import hashlib
import os
import threading
from unittest.mock import patch
from uuid import uuid4

import requests
from django.db import connection
from django.test import Client, TransactionTestCase
from requests.adapters import BaseAdapter

from core.models import ResumableUpload, UploadJob
from telestore import TeleStoreClient
from tests.files.test_api_resumable_upload import ResumableAPIFixture


class DjangoAdapter(BaseAdapter):
    """Route requests sessions into django.test.Client.

    Requests are serialized because the in-memory test database cannot run
    concurrent writers; the SDK still dispatches from several threads, so chunks
    reach the server out of order.
    """

    def __init__(self):
        super().__init__()
        self.lock = threading.Lock()
        self.offsets = []

    def send(self, request, **kwargs):
        path = request.url.split('example.test', 1)[1]
        headers = {f'HTTP_{name.upper().replace("-", "_")}': value for name, value in request.headers.items()
                   if name.lower() not in ('content-type', 'content-length')}
        content_type = request.headers.get('Content-Type', '')
        with self.lock:
            if request.method == 'PATCH':
                self.offsets.append(int(request.headers['Upload-Offset']))
            try:
                django_response = Client().generic(request.method, path, data=request.body or b'',
                                                   content_type=content_type, **headers)
            finally:
                if threading.current_thread() is not threading.main_thread():
                    # SDK worker threads each open their own connection; close it so
                    # PostgreSQL can drop the test database afterwards.
                    connection.close()
        response = requests.Response()
        response.status_code = django_response.status_code
        response._content = b'' if request.method == 'HEAD' else django_response.content
        response.headers.update({key: value for key, value in django_response.items()})
        response.url = request.url
        response.request = request
        return response

    def close(self):
        pass


class SDKParallelIntegrationTests(ResumableAPIFixture, TransactionTestCase):
    def sdk(self, adapter):
        sdk = TeleStoreClient(api_key=self.raw, base_url='https://example.test')
        sdk._session.mount('https://', adapter)
        return sdk

    def test_sdk_parallel_upload_stages_identical_bytes(self):
        data = os.urandom(4 * 37 + 3)
        adapter = DjangoAdapter()
        with self.settings(UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS=3):
            result = self.sdk(adapter).upload_resumable_async(data, filename='video.bin',
                                                              idempotency_key=str(uuid4()))
        job = UploadJob.objects.get(pk=result['upload_id'])
        with open(job.staged_path, 'rb') as handle:
            self.assertEqual(handle.read(), data)
        self.assertEqual(job.verification_evidence['server_sha256'], hashlib.sha256(data).hexdigest())
        receipt = ResumableUpload.objects.get()
        self.assertEqual(receipt.chunk_mode, 'parallel')
        self.assertEqual(receipt.status, ResumableUpload.STATUS_COMPLETED)
        self.assertEqual(sorted(adapter.offsets), list(range(0, len(data), 4)))

    def test_sdk_falls_back_to_sequential_when_server_disables_parallel(self):
        data = os.urandom(23)
        adapter = DjangoAdapter()
        with self.settings(UPLOAD_RESUMABLE_PARALLEL_ENABLED=False):
            self.sdk(adapter).upload_resumable_async(data, idempotency_key=str(uuid4()))
        self.assertEqual(adapter.offsets, list(range(0, 23, 4)))
        self.assertEqual(ResumableUpload.objects.get().chunk_mode, 'sequential')

    def test_sdk_resumes_a_partially_received_parallel_upload(self):
        data = os.urandom(40)
        key = str(uuid4())
        adapter = DjangoAdapter()
        sdk = self.sdk(adapter)
        calls = {'count': 0}
        original = DjangoAdapter.send

        def flaky(self_adapter, request, **kwargs):
            if request.method == 'PATCH':
                calls['count'] += 1
                if calls['count'] > 4:
                    raise requests.ConnectionError('network dropped')
            return original(self_adapter, request, **kwargs)

        with patch.object(DjangoAdapter, 'send', flaky), patch('telestore.adaptive.BACKOFF_MAX_SECONDS', 0.01):
            with self.assertRaises(Exception):
                sdk.upload_resumable_async(data, idempotency_key=key)
        partial = ResumableUpload.objects.get()
        self.assertEqual(sum(end - start for start, end in partial.received_ranges), 16)
        adapter.offsets.clear()
        result = sdk.upload_resumable_async(data, idempotency_key=key)
        self.assertEqual(len(adapter.offsets), 6)  # only the 24 missing bytes
        with open(UploadJob.objects.get(pk=result['upload_id']).staged_path, 'rb') as handle:
            self.assertEqual(handle.read(), data)
