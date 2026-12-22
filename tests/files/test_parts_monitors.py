"""Reconciler checks (layer L9): each one detects its violation and stays quiet otherwise."""
import os
import random
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone

from core.models import OperationalAlert, PartOrphan, ResumableUpload, StoredFile, StoredFilePart
from core.invariant_monitors import MONITORS, run_monitors
from files.parts import pipeline
from core.tasks import check_invariants_task
from tests.files.parts_support import SplitFixture
from tests.files.test_parts_reads import stored_multi_part


class MonitorTests(SplitFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.data = random.Random(5).randbytes(3 * 64)
        self.stored = stored_multi_part(self, self.data, 64)

    def violations(self, name):
        return MONITORS[name].check()

    def test_healthy_data_has_no_violations(self):
        failing = [result for result in run_monitors(record_alerts=False) if result.violations or result.error]
        self.assertEqual(failing, [])
        out = StringIO()
        call_command('check_part_invariants', stdout=out)
        self.assertIn('INV-PRT-001 ready_files_have_all_parts: OK', out.getvalue())

    @pytest.mark.invariant('INV-PRT-001')
    def test_ready_file_with_a_part_not_stored(self):
        StoredFilePart.objects.filter(file=self.stored, index=1).update(state='transferring')
        self.assertEqual(self.violations('ready_files_have_all_parts'), [f'file:{self.stored.pk}'])

    @pytest.mark.invariant('INV-PRT-002')
    def test_gap_between_parts(self):
        StoredFilePart.objects.filter(file=self.stored, index=2).update(offset=129)
        self.assertEqual(self.violations('part_ranges_tile_file'), [f'file:{self.stored.pk}'])

    @pytest.mark.invariant('INV-PRT-003')
    def test_stored_part_without_hash(self):
        part = StoredFilePart.objects.get(file=self.stored, index=0)
        StoredFilePart.objects.filter(pk=part.pk).update(sha256='')
        self.assertEqual(self.violations('stored_parts_have_hash_and_location'), [f'part:{part.pk}'])

    @pytest.mark.invariant('INV-PRT-004')
    def test_orphan_queue_entry_not_resolved_in_time(self):
        orphan = pipeline.queue_orphan(self.channel.pk, 4242, 'test')
        PartOrphan.objects.filter(pk=orphan.pk).update(created_at=timezone.now() - timedelta(hours=2))
        self.assertEqual(self.violations('orphan_part_messages'), [f'orphan:{orphan.pk}'])

    @pytest.mark.invariant('INV-PRT-006')
    def test_upload_with_more_part_files_than_its_window(self):
        upload_id = self.create(b'y' * 200).json()['upload_id']
        upload = ResumableUpload.objects.get(pk=upload_id)
        for index in range(3):
            open(pipeline.part_path(upload, index), 'wb').close()
        self.assertEqual(self.violations('uploads_within_window'), [f'upload:{upload_id} (3 parts on disk)'])

    @pytest.mark.invariant('INV-PRT-007')
    def test_lease_long_past_expiry(self):
        upload_id = self.create(b'y' * 200).json()['upload_id']
        part = StoredFilePart.objects.get(upload_id=upload_id, index=0)
        StoredFilePart.objects.filter(pk=part.pk).update(
            state='transferring', lease_expires_at=timezone.now() - timedelta(hours=1))
        self.assertIn(f'part:{part.pk} (lease_expired)', self.violations('stale_part_staging'))

    @pytest.mark.invariant('INV-PRT-008')
    def test_one_part_mirror_drift(self):
        legacy = StoredFile.objects.create(file_id='BQAD-m', message_id=3, original_filename='m', size_bytes=4,
                                           uploader=self.user, channel=self.channel, is_large_file=True)
        part = StoredFilePart.objects.get(file=legacy)
        StoredFile.all_objects.filter(pk=legacy.pk).update(message_id=4)   # bypasses the signal
        self.assertEqual(self.violations('single_part_mirrors_file'), [f'part:{part.pk}'])

    @pytest.mark.invariant('INV-PRT-009')
    def test_finalizing_upload_that_stalled(self):
        upload_id = self.create(b'y' * 200).json()['upload_id']
        ResumableUpload.objects.filter(pk=upload_id).update(status='finalizing',
                                                            updated_at=timezone.now() - timedelta(hours=7))
        self.assertIn(f'upload:{upload_id}', self.violations('stalled_split_uploads'))

    def test_command_alerts_and_fails_on_violations(self):
        StoredFilePart.objects.filter(file=self.stored, index=1).update(state='staged')
        with self.assertRaises(CommandError):
            call_command('check_part_invariants', '--alert', stdout=StringIO())
        alert = OperationalAlert.objects.get(dedupe_key='invariant:ready_files_have_all_parts')
        self.assertEqual(alert.severity, 'critical')

    def test_a_split_upload_still_sending_its_parts_is_not_a_stuck_finalize(self):
        """Split uploads stay finalizing, without a job, for as long as Telegram takes.
        The Stage 1 monitor must not alert on them (stalled_split_uploads does, later)."""
        upload_id = self.create(b'y' * 200).json()['upload_id']
        receipt = ResumableUpload.objects.filter(pk=upload_id)
        receipt.update(status='finalizing', updated_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(self.violations('finalizing_receipts_not_stuck'), [])
        self.assertEqual(self.violations('stalled_split_uploads'), [])
        receipt.update(updated_at=timezone.now() - timedelta(hours=7))
        self.assertEqual(self.violations('finalizing_receipts_not_stuck'), [])
        self.assertEqual(self.violations('stalled_split_uploads'), [f'upload:{upload_id}'])

    def test_both_commands_and_the_periodic_task_share_one_alert(self):
        StoredFilePart.objects.filter(file=self.stored, index=1).update(state='staged')
        with self.assertRaises(CommandError):
            call_command('check_part_invariants', '--alert', stdout=StringIO())
        with self.assertRaises(SystemExit):
            call_command('check_invariants', stdout=StringIO())
        outcome = check_invariants_task()
        self.assertEqual(outcome, {'monitors': len(MONITORS), 'failing': {'ready_files_have_all_parts': 1}})
        alert = OperationalAlert.objects.get()
        self.assertEqual((alert.alert_code, alert.occurrence_count, alert.detail),
                         ('invariant_violation.ready_files_have_all_parts', 3, {'count': 1}))
