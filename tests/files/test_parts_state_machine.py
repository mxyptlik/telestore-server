"""Hypothesis state machine over the real split-upload services (layer L4).

Rule names mirror the actions of specs/upload/Parts.tla. Each rule drives the
real code (HTTP views, files/parts/pipeline.py, core/recovery.py) with
FakeTelegram in place of Telegram. Every ledger rule INV-PRT-001..008 is
checked after every step; INV-PRT-009 (eventual completion) is checked at the
end of every run by a fair drain.
"""
import hashlib
from collections import Counter
import os
import random
from datetime import timedelta

import pytest
from django.db import transaction
from django.test import TestCase
from django.utils import timezone
from hypothesis import HealthCheck, event, settings as hsettings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule, run_state_machine_as_test

from core import recovery
from core.models import PartOrphan, ResumableUpload, StoredFile, StoredFilePart
from core.invariant_monitors import run_monitors
from files.parts import pipeline
from files.parts.layout import check_tiling
from files.parts.transport import operation_marker
from tests.files.parts_support import CHUNK, SplitFixture

PART = 32
SIZE = 3 * PART - 5          # three parts, the last one shorter
CHUNKS = list(range(0, SIZE, CHUNK))
WORKERS = ('w1', 'w2')
OUTCOMES = Counter()


class PartsMachine(RuleBasedStateMachine):
    """One split upload of SIZE bytes, two workers, hostile timing."""

    test = None   # the Django TestCase running us (set by the test method)

    def __init__(self):
        super().__init__()
        self.atomic = transaction.atomic()
        self.atomic.__enter__()
        t = self.test
        self.telegram = t.telegram
        self.telegram.messages.clear()
        self.data = random.Random(SIZE).randbytes(SIZE)
        self.digest = hashlib.sha256(self.data).hexdigest()
        created = t.create(self.data, sha256=self.digest)
        assert created.status_code == 201, created.content
        self.upload_id = created.json()['upload_id']
        self.workers = {w: None for w in WORKERS}   # w -> {'claim', 'sent'}
        self.corrupt = False
        self.crashes = 0
        self.file_state = 'none'

    def teardown(self):
        try:
            self.drain_and_check()
        finally:
            transaction.set_rollback(True)
            self.atomic.__exit__(None, None, None)

    # -- helpers ---------------------------------------------------------
    def upload(self):
        return ResumableUpload.objects.get(pk=self.upload_id)

    def parts(self):
        return list(StoredFilePart.objects.filter(upload_id=self.upload_id).order_by('index'))

    def part(self, index):
        return StoredFilePart.objects.get(upload_id=self.upload_id, index=index)

    def stored_file(self):
        return StoredFile.all_objects.filter(split_receipts__pk=self.upload_id).first()

    # -- client and receipt ----------------------------------------------
    @rule(offset=st.sampled_from(CHUNKS))
    def ReceiveChunk(self, offset):
        response = self.test.chunk(self.upload_id, offset, self.data[offset:offset + CHUNK])
        assert response.status_code in (200, 409, 410, 429), response.content
        if response.status_code == 429:
            assert response.json()['code'] == 'part_window_full'

    @precondition(lambda self: not self.corrupt)
    @rule(offset=st.sampled_from(CHUNKS))
    def ReceiveCorruptChunk(self, offset):
        piece = bytes(b ^ 0xFF for b in self.data[offset:offset + CHUNK])
        response = self.test.chunk(self.upload_id, offset, piece)
        # An already-received range is acknowledged without being rewritten.
        if response.status_code == 200 and response.json().get('chunk') != 'duplicate':
            self.corrupt = True

    @rule()
    def RequestFinalize(self):
        # The client sends its whole-file digest, as the web app and SDK do.
        response = self.test.complete(self.upload_id, self.data)
        assert response.status_code in (202, 409, 410), response.content

    @rule(roll=st.integers(0, 4))
    def AbandonUpload(self, roll):
        # Rarer than the other rules, so most runs get far enough to finalize.
        if roll == 0 and self.upload().status == ResumableUpload.STATUS_RECEIVING:
            ResumableUpload.objects.filter(pk=self.upload_id).update(expires_at=timezone.now() - timedelta(seconds=1))
            self.test.receipt(self.upload_id)

    # -- pipeline ----------------------------------------------------------
    @rule(index=st.integers(0, 2))
    def CompletePart(self, index):
        pipeline.complete_part(self.part(index).pk)

    @rule()
    def FoldHash(self):
        pipeline.fold_hash(self.upload_id)

    @rule(worker=st.sampled_from(WORKERS), index=st.integers(0, 2))
    def ClaimPart(self, worker, index):
        if self.workers[worker] is None:
            StoredFilePart.objects.filter(pk=self.part(index).pk).update(next_eligible_at=None)
            claim = pipeline.claim_part(self.part(index).pk)
            if claim is not None:
                self.workers[worker] = {'claim': claim, 'sent': None}

    def _claimed(self, worker):
        state = self.workers[worker]
        return state if state is not None and state['sent'] is None else None

    @rule(worker=st.sampled_from(WORKERS))
    def TelegramUpload(self, worker):
        state = self._claimed(worker)
        if state is None:
            return
        try:
            state['sent'] = pipeline.send_part(state['claim'], self.telegram)
        except pipeline.StagingGone:
            self.workers[worker] = None   # WorkerAbort

    @rule(worker=st.sampled_from(WORKERS), flood=st.booleans())
    def TelegramFail(self, worker, flood):
        """TelegramFail / TelegramFloodWait: nothing published, the part is released."""
        state = self._claimed(worker)
        if state is None:
            return
        pipeline.release_part(state['claim'], delay=0, error='flood_wait' if flood else 'telegram_failed')
        self.workers[worker] = None

    @rule(worker=st.sampled_from(WORKERS), published=st.booleans())
    def TelegramTimeout(self, worker, published):
        state = self._claimed(worker)
        if state is None:
            return
        part = StoredFilePart.objects.select_related('upload').get(pk=state['claim'].part_id)
        path = pipeline.part_path(part.upload, part.index)
        if published and os.path.isfile(path):
            with open(path, 'rb') as handle:
                self.telegram._publish(self.test.channel.chat_id, handle.read(), operation_marker(part.operation_token))
        self.workers[worker] = None

    @rule(worker=st.sampled_from(WORKERS))
    def CommitPart(self, worker):
        state = self.workers[worker]
        if state is None or state['sent'] is None:
            return
        pipeline.commit_part(state['claim'], state['sent'])
        self.workers[worker] = None

    @precondition(lambda self: self.crashes < 2)
    @rule(worker=st.sampled_from(WORKERS))
    def Crash(self, worker):
        if self.workers[worker] is not None:
            self.workers[worker] = None
            self.crashes += 1

    @rule(index=st.integers(0, 2))
    def ExpireLease(self, index):
        """Hostile timing: the lease runs out even if its worker is still alive."""
        part = self.part(index)
        StoredFilePart.objects.filter(pk=part.pk, lease_token__isnull=False).update(
            lease_expires_at=timezone.now() - timedelta(seconds=1))
        pipeline.expire_lease(part.pk)

    @rule(index=st.integers(0, 2))
    def RecoverPart(self, index):
        pipeline.recover_part(self.part(index).pk, self.telegram)

    @rule(index=st.integers(0, 2))
    def DropStaging(self, index):
        pipeline.drop_staging(self.part(index).pk)

    @rule()
    def Finalize(self):
        pipeline.finalize(self.upload_id)

    @rule()
    def CleanupAbandoned(self):
        if self.upload().status in pipeline.ENDED:
            pipeline.cleanup_abandoned(self.upload_id, self.telegram)

    @rule()
    def DeleteOrphan(self):
        """ClaimOrphan + CheckOrphan + DeleteOrphan for the oldest queued message."""
        orphan = PartOrphan.objects.filter(resolved_at__isnull=True).order_by('pk').first()
        if orphan is not None:
            pipeline.delete_orphan(orphan.pk, self.telegram)

    # -- the user ----------------------------------------------------------
    @rule()
    def TrashFile(self):
        stored = self.stored_file()
        if stored is not None and stored.deleted_at is None and stored.purged_at is None:
            recovery.soft_delete(stored.pk)

    @rule()
    def RestoreFile(self):
        stored = self.stored_file()
        if stored is not None and stored.deleted_at is not None and stored.purged_at is None:
            recovery.restore(stored.pk, self.test.user)

    @rule()
    def PurgeFile(self):
        stored = self.stored_file()
        if stored is not None and stored.deleted_at is not None and stored.purged_at is None:
            StoredFile.all_objects.filter(pk=stored.pk).update(recoverable_until=timezone.now() - timedelta(seconds=1))
            recovery.purge(stored.pk)

    # -- ledger rules, after every step -----------------------------------------
    @invariant()
    def ready_implies_complete(self):
        """INV-PRT-001 and INV-PRT-003."""
        stored = self.stored_file()
        if stored is None:
            return
        assert not self.corrupt, 'a file became ready from corrupted bytes'
        assert stored.content_sha256 == self.digest
        if stored.purged_at is not None:
            return
        parts = list(StoredFilePart.objects.filter(file=stored).order_by('index'))
        assert len(parts) == stored.part_count == 3
        assert all(p.state == 'stored' for p in parts)
        content = b''.join(self.telegram.data(self.test.channel.chat_id, p.message_id) for p in parts)
        assert content == self.data

    @invariant()
    def parts_cover_file(self):
        """INV-PRT-002."""
        check_tiling(self.parts(), SIZE)

    @invariant()
    def stored_part_matches_hash(self):
        """INV-PRT-003: what Telegram holds for a stored part is what was verified."""
        upload = self.upload()
        stored = self.stored_file()
        live = upload.status in pipeline.ACTIVE or (stored is not None and stored.purged_at is None)
        for part in self.parts():
            if part.state == 'stored' and live:
                data = self.telegram.data(self.test.channel.chat_id, part.message_id)
                assert hashlib.sha256(data).hexdigest() == part.sha256

    @invariant()
    def no_referenced_message_deleted(self):
        """INV-PRT-004: every message a live part points at still exists."""
        upload = self.upload()
        stored = self.stored_file()
        live = upload.status in pipeline.ACTIVE or (stored is not None and stored.purged_at is None)
        if not live:
            return
        for part in self.parts():
            if part.state == 'stored':
                assert (str(self.test.channel.chat_id), part.message_id) in self.telegram.messages, part.index

    @invariant()
    def window_bound(self):
        """INV-PRT-006: at most W part files on disk."""
        upload = self.upload()
        if upload.receipt_path and os.path.isdir(upload.receipt_path):
            assert len(os.listdir(upload.receipt_path)) <= upload.part_window

    @invariant()
    def crash_safe_states(self):
        """INV-PRT-007: a part that still needs its bytes has them on disk."""
        upload = self.upload()
        if upload.status not in pipeline.ACTIVE:
            return
        for part in self.parts():
            if part.state in ('staged', 'transferring'):
                assert not part.staging_deleted
                path = pipeline.part_path(upload, part.index)
                assert os.path.getsize(path) == part.size
            if part.staging_deleted:
                assert part.state == 'stored' and part.index < upload.hash_cursor

    @invariant()
    def monitors_agree(self):
        """The production checks (layer L9) report nothing on any reachable state."""
        results = run_monitors({'ready_files_have_all_parts', 'part_ranges_tile_file',
                                'stored_parts_have_hash_and_location', 'uploads_within_window',
                                'single_part_mirrors_file'}, record_alerts=False)
        assert len(results) == 5
        assert not any(result.violations or result.error for result in results), results

    # -- INV-PRT-009 at the end of every run -----------------------------------------
    def drain_step(self):
        StoredFilePart.objects.filter(upload_id=self.upload_id, lease_token__isnull=False).update(
            lease_expires_at=timezone.now() - timedelta(seconds=1))
        StoredFilePart.objects.filter(upload_id=self.upload_id).update(next_eligible_at=None)
        pipeline.pump(self.upload_id, self.telegram, dispatch=False)
        for part in self.parts():
            if part.state == 'staged':
                pipeline.transfer_part(part.pk, self.telegram)
        pipeline.delete_orphans(self.telegram)

    def drain_and_check(self):
        """Fair drain: no more crashes, workers finish, leases expire on time and a
        client that is still there keeps sending (INV-PRT-009)."""
        for worker, state in self.workers.items():
            if state is not None and state['sent'] is not None:
                pipeline.commit_part(state['claim'], state['sent'])
            self.workers[worker] = None
        OUTCOMES['before:' + self.upload().status] += 1
        for _ in range(30):
            if self.upload().status == ResumableUpload.STATUS_RECEIVING:
                for offset in CHUNKS:
                    self.ReceiveChunk(offset)
                self.RequestFinalize()
            self.drain_step()
            if self.upload().status in (ResumableUpload.STATUS_COMPLETED, *pipeline.ENDED):
                break
        upload = self.upload()
        OUTCOMES['after:' + upload.status] += 1
        assert upload.status != ResumableUpload.STATUS_RECEIVING, 'INV-PRT-009: the client could not finish'
        assert upload.status != ResumableUpload.STATUS_FINALIZING, 'INV-PRT-009: finalizing did not finish'
        if upload.status == ResumableUpload.STATUS_COMPLETED:
            assert not self.corrupt
        elif upload.status == ResumableUpload.STATUS_FAILED:
            assert self.corrupt, upload.error_code
        if upload.status in pipeline.ENDED:
            for _ in range(3):
                pipeline.cleanup_abandoned(self.upload_id, self.telegram)
                pipeline.delete_orphans(self.telegram)
            assert self.upload().receipt_path == ''
            assert self.telegram.messages == {}, 'messages of an ended upload were left behind'
        self.ready_implies_complete()


@pytest.mark.invariant('INV-PRT-001')
@pytest.mark.invariant('INV-PRT-002')
@pytest.mark.invariant('INV-PRT-003')
@pytest.mark.invariant('INV-PRT-004')
@pytest.mark.invariant('INV-PRT-006')
@pytest.mark.invariant('INV-PRT-007')
@pytest.mark.invariant('INV-PRT-009')
class PartsStateMachineTests(SplitFixture, TestCase):
    part_size = PART

    def test_state_machine(self):
        PartsMachine.test = self
        OUTCOMES.clear()
        run_state_machine_as_test(PartsMachine, settings=hsettings(
            max_examples=int(os.environ.get('PARTS_MACHINE_EXAMPLES', '12')), stateful_step_count=60,
            deadline=None, suppress_health_check=list(HealthCheck)))
        print('state machine outcomes:', dict(OUTCOMES))
        self.assertGreater(OUTCOMES['after:completed'], 0, OUTCOMES)
