"""L9: every production monitor passes on healthy data and catches a seeded violation."""
import hashlib
import io
import os
import time
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from core.invariant_monitors import MONITORS, run_monitors
from core.models import OperationalAlert, ResumableUpload, StoredFile, TelegramChannel, UploadJob
from tests.support.faults import crash_at
from tests.support.receipts import ReceiptHarness

DATA = b'0123456789'
DIGEST = hashlib.sha256(DATA).hexdigest()


def violations(name):
    return MONITORS[name].check()


class MonitorTests(TestCase):
    def setUp(self):
        self.harness = ReceiptHarness(self)
        self.upload_id = self.harness.create(DATA)

    def upload_everything(self):
        for offset in (0, 4, 8):
            self.assertEqual(self.harness.chunk(self.upload_id, offset, DATA[offset:offset + 4]).status_code, 200)
        self.assertEqual(self.harness.complete(self.upload_id, DIGEST).status_code, 202)
        return ResumableUpload.objects.select_related('upload_job').get(pk=self.upload_id)

    def test_monitors_pass_on_healthy_data(self):
        self.upload_everything()
        results = run_monitors(record_alerts=False)
        self.assertEqual({r.name: (r.violations, r.error) for r in results if r.violations or r.error}, {})
        self.assertEqual(len(results), len(MONITORS))

    @pytest.mark.invariant('INV-CHK-004')
    def test_receipt_ranges_well_formed_catches_overlap(self):
        self.harness.chunk(self.upload_id, 0, DATA[:4])
        self.assertEqual(violations('receipt_ranges_well_formed'), [])
        ResumableUpload.objects.filter(pk=self.upload_id).update(received_ranges=[[0, 4], [2, 6]])
        self.assertEqual(violations('receipt_ranges_well_formed'), [self.upload_id])

    @pytest.mark.invariant('INV-UPL-001')
    def test_completed_receipts_match_job_catches_digest_drift(self):
        upload = self.upload_everything()
        # Only API receipts store the digest (it is sent when the receipt is created);
        # give this browser receipt one to stand in for an API receipt.
        ResumableUpload.objects.filter(pk=self.upload_id).update(expected_sha256=DIGEST)
        self.assertEqual(violations('completed_receipts_match_job'), [])
        UploadJob.objects.filter(pk=upload.upload_job_id).update(verification_evidence={'server_sha256': '0' * 64})
        self.assertEqual(violations('completed_receipts_match_job'), [self.upload_id])

    @pytest.mark.invariant('INV-UPL-002')
    def test_one_job_per_receipt_catches_a_foreign_job(self):
        upload = self.upload_everything()
        self.assertEqual(violations('one_job_per_receipt'), [])
        UploadJob.objects.filter(pk=upload.upload_job_id).update(idempotency_key='resumable:someone-else')
        self.assertEqual(violations('one_job_per_receipt'), [f'receipt:{self.upload_id}'])

    @pytest.mark.invariant('INV-UPL-004')
    def test_finalizing_receipts_not_stuck_catches_an_abandoned_finalize(self):
        for offset in (0, 4, 8):
            self.harness.chunk(self.upload_id, offset, DATA[offset:offset + 4])
        self.assertTrue(crash_at('finalize_marked_before_staging',
                                 lambda: self.harness.complete(self.upload_id, DIGEST)).crashed)
        self.assertEqual(violations('finalizing_receipts_not_stuck'), [])  # still recent
        ResumableUpload.objects.filter(pk=self.upload_id).update(updated_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(violations('finalizing_receipts_not_stuck'), [self.upload_id])
        self.assertEqual(self.harness.finish(self.upload_id, DATA).status_code, 202)
        self.assertEqual(violations('finalizing_receipts_not_stuck'), [])

    @pytest.mark.invariant('INV-UPL-003')
    def test_successful_jobs_have_files_catches_a_job_without_a_file(self):
        upload = self.upload_everything()
        UploadJob.objects.filter(pk=upload.upload_job_id).update(status=UploadJob.STATUS_SUCCESS)
        self.assertEqual(violations('successful_jobs_have_files'), [str(upload.upload_job_id)])

    @pytest.mark.invariant('INV-DEL-001', 'INV-DEL-002')
    def test_deletion_monitors_catch_early_purge_and_missing_deadline(self):
        stored = StoredFile.all_objects.create(
            uploader=self.harness.user, original_filename='a.bin', mime_type='application/octet-stream',
            size_bytes=1, message_id=1, file_id='monitor-test', channel=TelegramChannel.objects.get())
        now = timezone.now()
        StoredFile.all_objects.filter(pk=stored.pk).update(deleted_at=now, recoverable_until=None)
        self.assertEqual(violations('trashed_files_have_recovery_deadline'), [str(stored.pk)])
        StoredFile.all_objects.filter(pk=stored.pk).update(recoverable_until=now + timedelta(days=60))
        self.assertEqual(violations('trashed_files_have_recovery_deadline'), [])
        StoredFile.all_objects.filter(pk=stored.pk).update(purged_at=now + timedelta(days=1))
        self.assertEqual(violations('no_purge_before_recovery_deadline'), [str(stored.pk)])
        StoredFile.all_objects.filter(pk=stored.pk).update(purged_at=now + timedelta(days=61))
        self.assertEqual(violations('no_purge_before_recovery_deadline'), [])

    @pytest.mark.invariant('INV-UPL-004')
    def test_staging_orphans_finds_the_copy_a_crash_leaves_behind(self):
        for offset in (0, 4, 8):
            self.harness.chunk(self.upload_id, offset, DATA[offset:offset + 4])
        self.assertTrue(crash_at('staging_written_before_job',
                                 lambda: self.harness.complete(self.upload_id, DIGEST)).crashed)
        self.assertEqual(self.harness.finish(self.upload_id, DATA).status_code, 202)
        with override_settings(INVARIANT_STAGING_ORPHAN_GRACE_SECONDS=3600):
            self.assertEqual(violations('staging_orphans'), [])  # too recent to call
        old = time.time() - 7200
        for path in Path(self.harness.staging.name).glob('*.ready'):
            os.utime(path, (old, old))
        orphans = violations('staging_orphans')
        self.assertEqual(len(orphans), 1)
        self.assertTrue(orphans[0].endswith('.ready'))

    def test_monitors_never_write_application_rows(self):
        self.upload_everything()
        before = {model: list(model.objects.values()) for model in (ResumableUpload, UploadJob)}
        run_monitors(record_alerts=False)
        self.assertEqual({model: list(model.objects.values()) for model in before}, before)


class CheckInvariantsCommandTests(TestCase):
    def setUp(self):
        self.harness = ReceiptHarness(self)
        self.upload_id = self.harness.create(DATA)
        self.harness.chunk(self.upload_id, 0, DATA[:4])

    def run_command(self, *args):
        out = io.StringIO()
        try:
            call_command('check_invariants', *args, stdout=out)
            code = 0
        except SystemExit as exc:
            code = exc.code
        return code, out.getvalue()

    @override_settings(FEATURE_FLAGS={'operational_alerts': True})
    def test_healthy_run_exits_zero_and_records_nothing(self):
        code, output = self.run_command()
        self.assertEqual(code, 0, output)
        self.assertIn('OK    receipt_ranges_well_formed', output)
        self.assertFalse(OperationalAlert.objects.exists())

    @override_settings(FEATURE_FLAGS={'operational_alerts': True})
    def test_violation_exits_one_and_records_one_deduplicated_alert(self):
        ResumableUpload.objects.filter(pk=self.upload_id).update(received_ranges=[[0, 4], [2, 6]])
        for _ in range(2):
            code, output = self.run_command('--only', 'receipt_ranges_well_formed')
            self.assertEqual(code, 1)
        self.assertIn('FAIL  receipt_ranges_well_formed', output)
        alert = OperationalAlert.objects.get()
        self.assertEqual((alert.alert_code, alert.severity, alert.dedupe_key),
                         ('invariant.violation', 'critical', 'invariant:receipt_ranges_well_formed'))
        self.assertEqual(alert.detail, {})  # no ids or user data in the alert

    def test_no_alerts_flag_and_json_output(self):
        ResumableUpload.objects.filter(pk=self.upload_id).update(received_ranges=[[0, 4], [2, 6]])
        code, output = self.run_command('--json', '--no-alerts')
        self.assertEqual(code, 1)
        self.assertIn('"violations": 1', output)
        self.assertFalse(OperationalAlert.objects.exists())

    def test_list_and_unknown_monitor(self):
        code, output = self.run_command('--list')
        self.assertEqual(code, 0)
        self.assertEqual(len(output.strip().splitlines()), len(MONITORS))
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command('check_invariants', '--only', 'nope')
