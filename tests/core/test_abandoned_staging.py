"""Copies left by a crash between staging and job creation are cleaned up safely (F-3)."""
import os
import tempfile
import time
from pathlib import Path

import pytest
from django.test import TestCase, override_settings

from core.models import UploadJob
from core.staging import FilesystemStagingBackend
from core.tasks import cleanup_abandoned_staging
from tests.support.faults import crash_at
from tests.support.receipts import ReceiptHarness

DATA = b'0123456789'


def age(root, hours=24):
    old = time.time() - hours * 3600
    for path in Path(root).iterdir():
        os.utime(path, (old, old))


def names(root):
    return sorted(path.name for path in Path(root).iterdir())


class AbandonedStagingBackendTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        override = override_settings(UPLOAD_STAGING_DIR=self.root, UPLOAD_STAGING_BACKEND='filesystem',
                                     UPLOAD_STAGING_ABANDONED_SECONDS=3600)
        override.enable()
        self.addCleanup(override.disable)
        self.backend = FilesystemStagingBackend()

    def test_marker_exists_until_the_copy_is_settled_or_deleted(self):
        kept, dropped = self.backend.write([b'a']), self.backend.write([b'b'])
        self.assertEqual(len(names(self.root)), 4)
        self.backend.settle(kept)
        self.backend.delete(dropped)
        self.assertEqual(names(self.root), [kept.key])

    def test_a_failed_write_leaves_nothing(self):
        with self.assertRaises(Exception):
            self.backend.write([b'a', object()])
        self.assertEqual(names(self.root), [])

    def test_recent_writes_are_left_alone(self):
        self.backend.write([b'a'])
        self.assertEqual(cleanup_abandoned_staging(), {'removed': 0, 'settled': 0})
        self.assertEqual(len(names(self.root)), 2)

    def test_a_crash_mid_write_is_cleaned_up(self):
        identifier = 'a' * 32
        for suffix in ('partial', 'writing'):
            Path(self.root, f'.{identifier}.{suffix}').write_bytes(b'half')
        age(self.root)
        self.assertEqual(cleanup_abandoned_staging(), {'removed': 1, 'settled': 0})
        self.assertEqual(names(self.root), [])

    def test_unknown_files_without_a_marker_are_never_deleted(self):
        # A restored database, a shared folder or an older release: we cannot
        # prove a crash left these, so they stay (the monitor still reports them).
        for name in ('b' * 32 + '.ready', 'holiday.exe', '.not-a-key.writing'):
            Path(self.root, name).write_bytes(b'keep')
        age(self.root)
        self.assertEqual(cleanup_abandoned_staging(), {'removed': 0, 'settled': 0})
        self.assertEqual(len(names(self.root)), 3)


@pytest.mark.invariant('INV-UPL-004')
class AbandonedStagingUploadTests(TestCase):
    def setUp(self):
        self.harness = ReceiptHarness(self)
        self.upload_id = self.harness.create(DATA)
        for offset in range(0, len(DATA), 4):
            self.harness.chunk(self.upload_id, offset, DATA[offset:offset + 4])
        self.root = self.harness.staging.name

    def test_accepted_uploads_leave_no_marker(self):
        self.assertEqual(self.harness.finish(self.upload_id, DATA).status_code, 202)
        self.assertEqual(names(self.root), [Path(UploadJob.objects.get().staged_path).name])

    def test_crash_orphan_is_removed_and_the_accepted_copy_kept(self):
        import hashlib
        digest = hashlib.sha256(DATA).hexdigest()
        self.assertTrue(crash_at('staging_written_before_job',
                                 lambda: self.harness.complete(self.upload_id, digest)).crashed)
        self.assertEqual(self.harness.finish(self.upload_id, DATA).status_code, 202)
        age(self.root)
        self.assertEqual(cleanup_abandoned_staging(), {'removed': 1, 'settled': 0})
        job = UploadJob.objects.get()
        self.assertEqual(names(self.root), [Path(job.staged_path).name])
        self.assertEqual(Path(job.staged_path).read_bytes(), DATA)

    def test_a_marker_left_after_the_job_was_recorded_never_costs_the_copy(self):
        self.assertEqual(self.harness.finish(self.upload_id, DATA).status_code, 202)
        copy = Path(UploadJob.objects.get().staged_path)
        copy.with_name(f'.{copy.stem}.writing').touch()  # crash between the commit and settle()
        age(self.root)
        self.assertEqual(cleanup_abandoned_staging(), {'removed': 0, 'settled': 1})
        self.assertEqual(copy.read_bytes(), DATA)
