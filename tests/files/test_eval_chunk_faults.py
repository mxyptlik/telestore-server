"""L5: crash Stage 1 at every crashpoint, restart, and check the ledger (INV-UPL-004)."""
import hashlib
import os
from pathlib import Path

import pytest
from django.test import TestCase

from core.models import ResumableUpload, StagedObject, UploadJob
from files import parallel_chunks
from tests.support.faults import crash_everywhere, crashpoints_matching, known_crashpoints
from tests.support.receipts import ReceiptHarness

DATA = b'0123456789'
DIGEST = hashlib.sha256(DATA).hexdigest()
PARALLEL_POINTS = crashpoints_matching('chunk_', 'finalize_', 'staging_')
SEQUENTIAL_POINTS = crashpoints_matching('sequential_', 'finalize_', 'staging_')


class CrashEverywhereTests(TestCase):
    def setUp(self):
        self.harness = ReceiptHarness(self)
        self.upload_id = None

    def run_crashes(self, *, parallel, points):
        harness = self.harness

        def setup():
            self.upload_id = harness.create(DATA, parallel=parallel)

        def scenario():
            order = (8, 0, 4) if parallel else (0, 4, 8)
            for offset in order:
                response = harness.chunk(self.upload_id, offset, DATA[offset:offset + 4])
                assert response.status_code == 200, response.content
            response = harness.complete(self.upload_id, DIGEST)
            assert response.status_code == 202, response.content

        def recover():
            # The process restarted; the client resumes and finalizes again.
            response = harness.finish(self.upload_id, DATA)
            assert response is not None and response.status_code == 202, response and response.content

        def check(point):
            upload = harness.assert_invariants(self.upload_id, DATA)
            assert upload.upload_job_id, f'not finalized after recovering from {point}'

        return crash_everywhere(scenario=scenario, recover=recover, check=check, setup=setup, points=points)

    @pytest.mark.invariant('INV-UPL-004', 'INV-CHK-001', 'INV-CHK-002', 'INV-CHK-004', 'INV-CHK-007', 'INV-CHK-008')
    def test_parallel_upload_survives_a_crash_at_every_crashpoint(self):
        report = self.run_crashes(parallel=True, points=PARALLEL_POINTS)
        report.assert_every_point_reached()
        self.assertEqual(len(report.crashed), 7)

    @pytest.mark.invariant('INV-UPL-004', 'INV-CHK-005')
    def test_sequential_upload_survives_a_crash_at_every_crashpoint(self):
        report = self.run_crashes(parallel=False, points=SEQUENTIAL_POINTS)
        report.assert_every_point_reached()

    def test_every_registered_crashpoint_is_exercised_by_a_fault_test(self):
        self.assertEqual(sorted(set(PARALLEL_POINTS) | set(SEQUENTIAL_POINTS)), known_crashpoints())


class LeaseExpiryFindingTests(TestCase):
    """F-1 (TLC, specs/upload/ChunksF1.cfg): the lease assumption, in the real code.

    If a chunk write takes longer than UPLOAD_RESUMABLE_CHUNK_LEASE_SECONDS, a
    second request may reserve and record the same bytes, and the stale writer
    can then overwrite recorded bytes. This test pins down the consequence: the
    receipt can briefly hold bytes that differ from what was recorded (the
    INV-CHK-003 assumption), but finalize never accepts them (INV-UPL-001).
    """

    @pytest.mark.invariant('INV-CHK-003', 'INV-UPL-001')
    def test_a_stale_writer_is_caught_by_the_finalize_digest(self):
        harness = ReceiptHarness(self)
        upload_id = harness.create(DATA)
        receipts = ResumableUpload.objects.filter(user=harness.user)
        for offset in (4, 8):
            self.assertEqual(harness.chunk(upload_id, offset, DATA[offset:offset + 4]).status_code, 200)
        stale = parallel_chunks.reserve(receipts, upload_id, 0, 4, max_parallel=3)
        self.assertEqual(stale.outcome, 'reserved')
        with harness.later():  # the stale writer stalls past its lease
            self.assertEqual(harness.chunk(upload_id, 0, DATA[:4]).status_code, 200)
            upload = harness.receipt(upload_id)
            self.assertEqual(upload.received_ranges, [[0, 10]])
            # The stale request finally writes (different bytes, e.g. a buggy client) ...
            parallel_chunks.write_at(upload.receipt_path, 0, b'WXYZ')
            # ... and cannot commit: its reservation was dropped when it expired.
            self.assertIsNone(parallel_chunks.commit(receipts, upload_id, stale.token, 0, 4))
        self.assertEqual(Path(upload.receipt_path).read_bytes(), b'WXYZ' + DATA[4:])  # the risk F-1 describes
        response = harness.complete(upload_id, DIGEST)
        self.assertEqual((response.status_code, response.json()['code']), (409, 'checksum_mismatch'))
        self.assertFalse(UploadJob.objects.exists())
        self.assertEqual(harness.finish(upload_id, DATA).status_code, 202)
        harness.assert_invariants(upload_id, DATA)


class OrphanedStagingFindingTests(TestCase):
    """F-3 (crashpoint staging_written_before_job): a crash after the staged copy
    is written but before the job row commits leaves a staged file no database
    row points to. The retry stages a new copy and succeeds; the orphan is only
    found by the staging_orphans monitor (core/invariant_monitors.py)."""

    def test_crash_between_staging_and_job_commit_leaves_an_orphan(self):
        from tests.support.faults import crash_at
        harness = ReceiptHarness(self)
        upload_id = harness.create(DATA)
        for offset in (0, 4, 8):
            harness.chunk(upload_id, offset, DATA[offset:offset + 4])
        outcome = crash_at('staging_written_before_job', lambda: harness.complete(upload_id, DIGEST))
        self.assertTrue(outcome.crashed)
        self.assertEqual(harness.finish(upload_id, DATA).status_code, 202)
        staged_files = {str(path.resolve()) for path in Path(harness.staging.name).rglob('*') if path.is_file()}
        referenced = {str(Path(job.staged_path).resolve()) for job in UploadJob.objects.all()}
        self.assertEqual(StagedObject.objects.count(), 1)
        self.assertEqual(len(staged_files - referenced), 1, 'expected exactly one orphaned staged copy')
        self.assertTrue(all(os.path.exists(path) for path in referenced))
