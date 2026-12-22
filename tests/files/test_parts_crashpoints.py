"""Every Stage 2 crashpoint: crash there, recover, check the ledger rules (layer L5).

The scenario exercises every commit boundary at least once: a confirmed
failure, a timed-out send whose message was published, normal sends,
finalize, then trash and purge with guarded deletion. The armed crashpoint
fires once; the "worker" dies (the exception escapes), and the sweeper-style
driver carries on, as a restarted worker would.
"""
import hashlib
import random
from datetime import timedelta

import pytest
from django.test import TestCase
from django.utils import timezone

from core import crashpoints, recovery
from core.crashpoints import SimulatedCrash
from core.models import PartOrphan, ResumableUpload, StoredFile, StoredFilePart
from core.invariant_monitors import run_monitors
from files.parts import pipeline
from files.parts.layout import check_tiling
from tests.files.parts_support import CHUNK, PART, SplitFixture
from tests.support.faults import exercises_crashpoints

DATA = random.Random(7).randbytes(3 * PART + 9)


def survive(step, *args, **kwargs):
    try:
        return step(*args, **kwargs)
    except SimulatedCrash:
        return 'crashed'


class CrashRecoveryScenario(SplitFixture, TestCase):
    def setUp(self):
        super().setUp()
        crashpoints.reset()
        self.addCleanup(crashpoints.reset)

    def drive(self, upload_id, rounds=40):
        for _ in range(rounds):
            # Time passes: leases of dead workers expire, back-off ends.
            StoredFilePart.objects.filter(upload_id=upload_id, lease_token__isnull=False).update(
                lease_expires_at=timezone.now() - timedelta(seconds=1))
            StoredFilePart.objects.filter(upload_id=upload_id).update(next_eligible_at=None)
            survive(pipeline.pump, upload_id, self.telegram, dispatch=False)
            for part_id in StoredFilePart.objects.filter(upload_id=upload_id, state='staged').values_list('pk', flat=True):
                survive(pipeline.transfer_part, part_id, self.telegram)
            upload = ResumableUpload.objects.get(pk=upload_id)
            if upload.status == ResumableUpload.STATUS_COMPLETED and not upload.receipt_path:
                return

    def drain_orphans(self):
        for _ in range(10):
            PartOrphan.objects.filter(resolution='deleting').update(claimed_at=timezone.now() - timedelta(hours=1))
            survive(pipeline.delete_orphans, self.telegram)
            if not PartOrphan.objects.filter(resolved_at__isnull=True).exists():
                return

    def run_scenario(self, name):
        self.telegram.script.extend(['fail', 'unknown_sent'])
        with crashpoints.armed(name):
            upload_id = self.upload_all(DATA)
            self.drive(upload_id)
            upload = ResumableUpload.objects.get(pk=upload_id)
            self.assertEqual(upload.status, 'completed', f'{name}: upload did not complete after recovery')
            stored = upload.result_file
            # INV-PRT-001 / 005: the ready file reads back byte-identical.
            response = self.client.get(f'/files/download/{stored.file_id}/')
            self.assertEqual(b''.join(response.streaming_content), DATA)
            self.assertEqual(stored.content_sha256, hashlib.sha256(DATA).hexdigest())
            self.assertEqual(upload.receipt_path, '')
            # INV-PRT-004: only the stored parts' messages remain after deletion runs.
            self.drain_orphans()
            parts = {p.message_id for p in StoredFilePart.objects.filter(file=stored)}
            self.assertEqual(set(self.telegram.message_ids()), parts)
            # INV-PRT-002 / 003: the parts tile the file and each stored part's bytes match its hash.
            rows = list(StoredFilePart.objects.filter(file=stored).order_by('index'))
            check_tiling(rows, stored.size_bytes)
            for row in rows:
                held = self.telegram.data(self.channel.chat_id, row.message_id)
                self.assertEqual(hashlib.sha256(held).hexdigest(), row.sha256, f'{name}: part {row.index}')
            # Every production monitor is quiet after recovery.
            failing = [result for result in run_monitors(record_alerts=False) if result.violations or result.error]
            self.assertEqual(failing, [], name)
            # Trash and purge: everything goes, through the guarded queue.
            recovery.soft_delete(stored.pk)
            StoredFile.all_objects.filter(pk=stored.pk).update(recoverable_until=timezone.now() - timedelta(seconds=1))
            survive(recovery.purge, stored.pk)
            self.drain_orphans()
        self.assertGreaterEqual(crashpoints.hits(name), 1, f'scenario never reached crashpoint {name}')
        self.assertEqual(self.telegram.message_ids(), [])
        self.assertFalse(PartOrphan.objects.filter(resolved_at__isnull=True).exists())


def _make(name):
    # The scenario checks every rule named here after each crash; INV-PRT-009 is
    # "the upload still completes after recovery".
    @pytest.mark.invariant('INV-PRT-001')
    @pytest.mark.invariant('INV-PRT-002')
    @pytest.mark.invariant('INV-PRT-003')
    @pytest.mark.invariant('INV-PRT-004')
    @pytest.mark.invariant('INV-PRT-005')
    @pytest.mark.invariant('INV-PRT-007')
    @pytest.mark.invariant('INV-PRT-009')
    @exercises_crashpoints(name)
    def test(self):
        self.run_scenario(name)
    test.__name__ = f'test_crash_at_{name}'
    return test


for _name in pipeline.CRASHPOINTS:
    setattr(CrashRecoveryScenario, f'test_crash_at_{_name}', _make(_name))
