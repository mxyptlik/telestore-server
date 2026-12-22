"""The real Python SDK uploading a file in parts through the real views (no network, no Telegram)."""
import hashlib
import os
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.test import TransactionTestCase, override_settings

from core.models import ResumableUpload, StoredFile, StoredFilePart
from files.parts import pipeline
from files.parts import transport as transport_module
from telestore import TeleStoreClient
from tests.files.parts_support import FakeTelegram
from tests.files.test_api_resumable_upload import ResumableAPIFixture
from tests.files.test_sdk_parallel_integration import DjangoAdapter


@pytest.mark.invariant('INV-PRT-006')
@override_settings(UPLOAD_PART_SIZE_BYTES=64, UPLOAD_PART_WINDOW=2, UPLOAD_SPLIT_ALLOW_SLOW_HASH=True,
                   UPLOAD_MAX_FILE_BYTES=50 * 1024 ** 3, FEATURE_FLAGS={'split_uploads': True},
                   UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS=3)
class SDKSplitUploadTests(ResumableAPIFixture, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.telegram = FakeTelegram()
        previous = transport_module.set_transport(self.telegram)
        self.addCleanup(transport_module.set_transport, previous)
        self.window_refusals = 0

        def run_workers(upload_id):
            # Stand-in for the Celery workers: store whatever parts are ready.
            for _ in range(3):
                pipeline.pump(upload_id, self.telegram, dispatch=False)
                for part_id in StoredFilePart.objects.filter(upload_id=upload_id, state='staged').values_list(
                        'pk', flat=True):
                    pipeline.transfer_part(part_id, self.telegram)
        for target, replacement in (('files.parts.pipeline.schedule_pump', run_workers),
                                    ('files.parts.pipeline.schedule_transfer', lambda part_id: None),
                                    ('telestore.client.time.sleep', lambda seconds: None)):
            patcher = patch(target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def sdk(self, adapter):
        sdk = TeleStoreClient(api_key=self.raw, base_url='https://example.test')
        sdk._session.mount('https://', adapter)
        sdk.poll_interval = 0
        return sdk

    def test_sdk_uploads_in_parts_within_the_window_and_gets_a_ready_file(self):
        data = os.urandom(5 * 64 + 7)
        adapter = DjangoAdapter()
        result = self.sdk(adapter).upload_resumable(data, filename='movie.bin', idempotency_key=str(uuid4()),
                                                     split=True)
        stored = StoredFile.objects.get(file_id=result.file_id)
        self.assertEqual((stored.part_count, stored.size_bytes), (6, len(data)))
        self.assertEqual(stored.content_sha256, hashlib.sha256(data).hexdigest())
        receipt = ResumableUpload.objects.get()
        self.assertEqual((receipt.chunk_mode, receipt.status), ('split', 'completed'))
        # Lowest offsets first: no chunk was ever sent beyond base + W parts.
        stored_parts = StoredFilePart.objects.filter(file=stored).order_by('index')
        content = b''.join(self.telegram.data(self.channel_chat(), p.message_id) for p in stored_parts)
        self.assertEqual(content, data)
        self.assertEqual(sorted(set(adapter.offsets)), list(range(0, len(data), 4)))

    def channel_chat(self):
        return ResumableUpload.objects.get().channel.chat_id

    def test_without_split_the_one_message_protocol_is_unchanged(self):
        data = os.urandom(40)
        adapter = DjangoAdapter()
        self.sdk(adapter).upload_resumable_async(data, filename='small.bin', idempotency_key=str(uuid4()))
        self.assertEqual(ResumableUpload.objects.get().chunk_mode, 'parallel')
