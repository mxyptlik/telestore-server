"""The TLC counterexamples of specs/upload/README.md, replayed against the code.

Each test drives the real pipeline through the interleaving TLC found, and
checks the rule the original design broke. They fail if the guard that fixed
the design is removed. The last test covers a guard the model abstracts
(bytes changing on disk after the part was verified).
"""
import os
import random
from datetime import timedelta

import pytest
from django.test import TestCase
from django.utils import timezone

from core.models import PartOrphan, StoredFilePart
from files.parts import pipeline
from tests.files.parts_support import CHUNK, PART, FakeTelegram, SplitFixture

DATA = random.Random(11).randbytes(2 * PART)


class RecoveryDuringDeletion(FakeTelegram):
    """A deleter that is slow between its reference check and the delete call:
    recovery of ``part_id`` runs in that gap (counterexample 1)."""

    def __init__(self, inner, part_id):
        self.__dict__.update(inner.__dict__)
        self.part_id = part_id
        self.recovery = None

    def delete(self, chat_id, message_id):
        if self.recovery is None:
            self.recovery = pipeline.recover_part(self.part_id, self)
        super().delete(chat_id, message_id)


class CounterexampleTests(SplitFixture, TestCase):
    def send_part(self, upload_id, index):
        for offset in range(index * PART, (index + 1) * PART, CHUNK):
            response = self.chunk(upload_id, offset, DATA[offset:offset + CHUNK])
            self.assertEqual(response.status_code, 200, response.content)
        pipeline.pump(upload_id, self.telegram, dispatch=False)
        return StoredFilePart.objects.get(upload_id=upload_id, index=index)

    def finish(self, upload_id):
        StoredFilePart.objects.filter(upload_id=upload_id).update(next_eligible_at=None)
        self.assertEqual(self.complete(upload_id, DATA).status_code, 202)
        self.assertEqual(self.drive(upload_id), 'completed')
        file_id = self.receipt(upload_id)['file_id']
        response = self.client.get(f'/files/download/{file_id}/')
        self.assertEqual(b''.join(response.streaming_content), DATA)

    @pytest.mark.invariant('INV-PRT-004')
    @pytest.mark.invariant('INV-PRT-007')
    def test_1_recovery_never_adopts_a_message_queued_for_deletion(self):
        upload_id = self.create(DATA).json()['upload_id']
        part = self.send_part(upload_id, 0)
        self.assertEqual(part.state, 'staged')
        claim = pipeline.claim_part(part.pk)
        sent = pipeline.send_part(claim, self.telegram)            # message m holds part 0
        StoredFilePart.objects.filter(pk=part.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
        self.assertTrue(pipeline.expire_lease(part.pk))           # the worker was slow
        self.assertFalse(pipeline.commit_part(claim, sent))       # lease lost: m is queued
        orphan = PartOrphan.objects.get(message_id=sent.message_id)
        slow = RecoveryDuringDeletion(self.telegram, part.pk)
        self.assertEqual(pipeline.delete_orphan(orphan.pk, slow), 'deleted')
        self.assertEqual(slow.recovery, "staged")                 # not "stored" on m
        part.refresh_from_db()
        self.assertEqual(part.state, 'staged')
        self.assertNotIn(sent.message_id, self.telegram.message_ids())
        # NoReferencedMessageDeleted: no stored part points at a deleted message.
        self.send_part(upload_id, 1)
        self.finish(upload_id)
        for stored in StoredFilePart.objects.filter(upload_id=upload_id):
            self.assertIn(stored.message_id, self.telegram.message_ids())

    @pytest.mark.invariant('INV-PRT-007')
    def test_3_staging_is_kept_until_the_part_is_folded_into_the_file_hash(self):
        upload_id = self.create(DATA).json()['upload_id']
        later = self.send_part(upload_id, 1)                      # part 1 arrives first
        self.assertEqual(pipeline.transfer_part(later.pk, self.telegram), 'stored')
        self.assertFalse(pipeline.drop_staging(later.pk))         # hash cursor is still at part 0
        later.refresh_from_db()
        self.assertFalse(later.staging_deleted)
        upload = later.upload
        self.assertTrue(os.path.isfile(pipeline.part_path(upload, 1)))
        self.send_part(upload_id, 0)
        self.finish(upload_id)

    @pytest.mark.invariant('INV-PRT-003')
    @pytest.mark.invariant('INV-PRT-001')
    def test_staging_bytes_changed_after_verification_fail_the_upload(self):
        upload_id = self.create(DATA).json()['upload_id']   # no client digest to fall back on
        for offset in range(0, PART, CHUNK):
            self.assertEqual(self.chunk(upload_id, offset, DATA[offset:offset + CHUNK]).status_code, 200)
        part = StoredFilePart.objects.get(upload_id=upload_id, index=0)
        self.assertTrue(pipeline.complete_part(part.pk))       # sha256 recorded
        path = pipeline.part_path(part.upload, 0)
        with open(path, 'r+b') as handle:                       # disk rot after verification
            handle.write(b'\x00' if DATA[0] else b'\x01')
        pipeline.pump(upload_id, self.telegram, dispatch=False)
        receipt = self.receipt(upload_id)
        self.assertEqual((receipt['status'], receipt.get('error_code')), ('failed', 'staging_corrupted'))
        self.assertFalse(StoredFilePart.objects.filter(upload_id=upload_id, file__isnull=False).exists())
