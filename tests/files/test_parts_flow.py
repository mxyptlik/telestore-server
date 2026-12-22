"""Stage 2 end to end: split receipts, window, pipeline, finalize and download."""
import hashlib
import os
import random

import pytest
from django.test import TestCase

from core.models import PartOrphan, ResumableUpload, StoredFile, StoredFilePart
from files.parts import pipeline
from tests.files.parts_support import CHUNK, PART, SplitFixture


def blob(size, seed=1):
    return random.Random(seed).randbytes(size)


class SplitFlowTests(SplitFixture, TestCase):
    def test_receipt_advertises_parts_and_window(self):
        data = blob(PART * 3 + 5)
        body = self.create(data).json()
        self.assertEqual(body['chunk_mode'], 'split')
        self.assertEqual((body['part_size'], body['part_window'], body['part_count']), (PART, 2, 4))
        self.assertEqual(body['window_end'], 2 * PART)

    @pytest.mark.invariant('INV-PRT-006')
    def test_chunk_beyond_window_is_refused_with_retry_after(self):
        data = blob(PART * 3)
        upload_id = self.create(data).json()['upload_id']
        refused = self.chunk(upload_id, 2 * PART, data[2 * PART:2 * PART + CHUNK])
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(refused.json()['code'], 'part_window_full')
        self.assertIn('Retry-After', refused)
        self.assertEqual(self.receipt(upload_id)['received_bytes'], 0)

    @pytest.mark.invariant('INV-PRT-001')
    def test_upload_finalizes_and_downloads_byte_identical(self):
        data = blob(PART * 3 + 17)
        order = list(range(0, len(data), CHUNK))
        random.Random(4).shuffle(order)
        upload_id = self.upload_all(data, order=order)
        self.assertEqual(self.drive(upload_id), 'completed')
        receipt = self.receipt(upload_id)
        self.assertEqual(receipt['status'], 'completed')
        stored = StoredFile.objects.get(file_id=receipt['file_id'])
        self.assertEqual((stored.part_count, stored.size_bytes), (4, len(data)))
        self.assertEqual(stored.content_sha256, hashlib.sha256(data).hexdigest())
        self.assertEqual(StoredFilePart.objects.filter(file=stored, state='stored').count(), 4)
        response = self.client.get(f'/files/download/{stored.file_id}/')
        self.assertEqual(response.status_code, 200, getattr(response, 'content', b'')[:200])
        self.assertEqual(b''.join(response.streaming_content), data)
        upload = ResumableUpload.objects.get(pk=upload_id)
        self.assertEqual(upload.receipt_path, '')

    def test_wrong_client_digest_fails_and_queues_messages(self):
        data = blob(PART * 2)
        upload_id = self.upload_all(data, digest=False)
        ResumableUpload.objects.filter(pk=upload_id).update(expected_sha256='0' * 64)
        self.assertEqual(self.drive(upload_id), 'failed')
        self.assertEqual(self.receipt(upload_id)['error_code'], 'checksum_mismatch')
        pipeline.pump(upload_id, self.telegram, dispatch=False)
        pipeline.delete_orphans(self.telegram)
        self.assertEqual(self.telegram.message_ids(), [])
        self.assertFalse(StoredFile.objects.exists())


class ParkedPartTests(SplitFixture, TestCase):
    @pytest.mark.invariant('INV-PRT-009')
    def test_part_that_used_every_attempt_is_reported_and_retry_finishes_the_upload(self):
        from django.test import override_settings
        data = blob(PART * 2, seed=9)
        with override_settings(UPLOAD_PART_MAX_ATTEMPTS=2):
            self.telegram.script.extend(['fail'] * 4)      # every send fails until both parts give up
            upload_id = self.upload_all(data)
            for _ in range(4):
                StoredFilePart.objects.filter(upload_id=upload_id).update(next_eligible_at=None)
                self.drive(upload_id)
            receipt = self.receipt(upload_id)
            # A clear, retryable failure: still finalizing, both parts parked, nothing lost.
            self.assertEqual((receipt['status'], receipt['parts_failed']), ('finalizing', 2))
            self.assertEqual(self.telegram.uploads, 4)
            for parked in pipeline.parked_parts(ResumableUpload.objects.get(pk=upload_id)):
                self.assertTrue(pipeline.retry_parked_part(parked.pk))
                self.assertFalse(pipeline.retry_parked_part(parked.pk))   # no longer parked
            self.assertEqual(self.drive(upload_id), 'completed')
        stored = StoredFile.objects.get(file_id=self.receipt(upload_id)['file_id'])
        response = self.client.get(f'/files/download/{stored.file_id}/')
        self.assertEqual(b''.join(response.streaming_content), data)


class SizeMismatchTests(SplitFixture, TestCase):
    @pytest.mark.invariant('INV-PRT-003')
    def test_a_message_of_the_wrong_size_is_never_recorded_as_the_part(self):
        data = blob(PART * 2, seed=12)
        self.telegram.script.append('short')
        upload_id = self.upload_all(data)
        for _ in range(3):
            StoredFilePart.objects.filter(upload_id=upload_id).update(next_eligible_at=None)
            status = self.drive(upload_id)
        self.assertEqual(status, 'completed')
        stored = StoredFile.objects.get(file_id=self.receipt(upload_id)['file_id'])
        for part in StoredFilePart.objects.filter(file=stored):
            held = self.telegram.data(self.channel.chat_id, part.message_id)
            self.assertEqual(hashlib.sha256(held).hexdigest(), part.sha256)
        self.assertEqual(PartOrphan.objects.get().reason, 'size_mismatch')
        pipeline.delete_orphans(self.telegram)
        self.assertEqual(len(self.telegram.message_ids()), 2)
