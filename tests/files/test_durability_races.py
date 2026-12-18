from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core.models import APIKey, ResumableUpload, TelegramChannel, UploadJob, User
from core.staging import StagingCapacityError, StagingIntegrityError
from core.tasks import cleanup_expired_resumable_uploads
from files.views import complete_resumable_upload, create_resumable_upload, create_upload_job, resumable_upload_chunk


def receipt_for(user, channel, path, expected, received=0):
    return ResumableUpload.objects.create(
        user=user, channel=channel, original_filename='drill.bin',
        mime_type='application/octet-stream', receipt_path=str(path),
        expected_size_bytes=expected, received_size_bytes=received,
        expires_at=timezone.now() + timedelta(minutes=10),
    )


class ReceiptBoundaryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='receipt-boundary')
        self.channel = TelegramChannel.objects.create(name='Boundary', chat_id='-10011')

    @override_settings(UPLOAD_RESUMABLE_CHUNK_MAX_BYTES=4, UPLOAD_DISK_MIN_FREE_BYTES=1)
    def test_oversized_chunk_preserves_offset_then_exact_limit_succeeds(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'receipt.part'
            receipt = receipt_for(self.user, self.channel, path, 4)
            for contents, expected in ((b'abcde', 400), (b'abcd', 200)):
                request = RequestFactory().patch('/', contents,
                    content_type='application/offset+octet-stream', HTTP_UPLOAD_OFFSET='0')
                request.user = self.user
                self.assertEqual(resumable_upload_chunk(request, receipt.pk).status_code, expected)
                receipt.refresh_from_db()
                self.assertEqual(receipt.received_size_bytes, 4 if expected == 200 else 0)
            self.assertEqual(path.read_bytes(), b'abcd')

    @override_settings(UPLOAD_USER_ACTIVE_BYTES=2 * 1024**3, UPLOAD_MAX_FILE_BYTES=2 * 1024**3)
    def test_exact_two_gib_receipt_is_admitted_but_one_byte_over_is_rejected(self):
        with TemporaryDirectory() as directory, override_settings(UPLOAD_RESUMABLE_DIR=directory):
            with patch('files.views._resumable_channel_for_user', return_value=self.channel):
                for size, expected in ((2 * 1024**3 + 1, 400), (2 * 1024**3, 201)):
                    request = RequestFactory().post('/', {'size_bytes': size, 'filename': 'drill.bin'})
                    request.user = self.user
                    self.assertEqual(create_resumable_upload(request).status_code, expected)
            self.assertEqual(ResumableUpload.objects.count(), 1)
            self.assertEqual(next(Path(directory).iterdir()).stat().st_size, 0)

    def test_standard_telegram_limit_accepts_exact_boundary_and_rejects_one_more_byte(self):
        limit = 4000 * 512 * 1024
        with TemporaryDirectory() as directory, override_settings(UPLOAD_RESUMABLE_DIR=directory):
            with patch('files.views._resumable_channel_for_user', return_value=self.channel):
                for size, expected_status in ((limit + 1, 400), (limit, 201)):
                    request = RequestFactory().post('/', {'size_bytes': size, 'filename': 'drill.bin'})
                    request.user = self.user
                    self.assertEqual(create_resumable_upload(request).status_code, expected_status)
            self.assertEqual(ResumableUpload.objects.get().expected_size_bytes, limit)

    @override_settings(UPLOAD_DISK_MIN_FREE_BYTES=1)
    def test_truncated_receipt_returns_actual_offset_and_can_resume(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'receipt.part'
            path.write_bytes(b'ab')
            receipt = receipt_for(self.user, self.channel, path, 4, 4)
            complete = RequestFactory().post('/')
            complete.user = self.user
            result = complete_resumable_upload(complete, receipt.pk)
            self.assertEqual(result.status_code, 409)
            self.assertEqual(result['Upload-Offset'], '2')
            self.assertFalse(UploadJob.objects.exists())
            receipt.refresh_from_db()
            self.assertEqual(receipt.status, ResumableUpload.STATUS_RECEIVING)

            chunk = RequestFactory().patch('/', b'cd', content_type='application/offset+octet-stream',
                                           HTTP_UPLOAD_OFFSET='2')
            chunk.user = self.user
            self.assertEqual(resumable_upload_chunk(chunk, receipt.pk).status_code, 200)
            with patch('files.views.publish_outbox_entry', return_value=None):
                self.assertEqual(complete_resumable_upload(complete, receipt.pk).status_code, 202)
            self.assertEqual(UploadJob.objects.get().size_bytes, 4)

    def test_staging_discards_bytes_when_source_length_changes(self):
        with TemporaryDirectory() as directory, override_settings(UPLOAD_STAGING_DIR=directory):
            source = SimpleUploadedFile('short.bin', b'abc')
            source.size = 4
            with self.assertRaises(StagingIntegrityError):
                create_upload_job(uploaded_file=source, user=self.user, api_key=None,
                                  channel=self.channel, mime_type='application/octet-stream')
            self.assertFalse(UploadJob.objects.exists())
            self.assertEqual(list(Path(directory).iterdir()), [])

    @override_settings(UPLOAD_DISK_MIN_FREE_BYTES=10)
    def test_disk_floor_during_finalization_preserves_receipt_for_retry(self):
        with TemporaryDirectory() as directory, TemporaryDirectory() as staging, self.settings(UPLOAD_STAGING_DIR=staging):
            path = Path(directory) / 'receipt.part'
            path.write_bytes(b'data')
            receipt = receipt_for(self.user, self.channel, path, 4, 4)
            request = RequestFactory().post('/')
            request.user = self.user

            with patch('core.staging.shutil.disk_usage', return_value=SimpleNamespace(free=13)):
                self.assertEqual(complete_resumable_upload(request, receipt.pk).status_code, 507)
            self.assertFalse(UploadJob.objects.exists())
            receipt.refresh_from_db()
            self.assertEqual(receipt.status, ResumableUpload.STATUS_RECEIVING)
            self.assertEqual(path.read_bytes(), b'data')
            self.assertEqual(list(Path(staging).iterdir()), [])

            with patch('files.views.publish_outbox_entry', return_value=None):
                self.assertEqual(complete_resumable_upload(request, receipt.pk).status_code, 202)
            receipt.refresh_from_db()
            self.assertEqual(receipt.upload_job_id, UploadJob.objects.get().pk)
            self.assertFalse(path.exists())

    def test_concurrent_accepted_api_request_survives_duplicate_disk_pressure(self):
        from hashlib import sha256
        from uuid import uuid4

        key = APIKey.objects.create(user=self.user, key=APIKey.generate_key())
        request_key = f'api:{uuid4()}'
        source = SimpleUploadedFile('data.bin', b'data')

        def accepted_elsewhere(_chunks):
            UploadJob.objects.create(user=self.user, api_key=key, channel=self.channel,
                original_filename=source.name, size_bytes=source.size, mime_type='application/octet-stream',
                idempotency_key=request_key, task_id='accepted-task',
                verification_evidence={'server_sha256': sha256(b'data').hexdigest()})
            raise StagingCapacityError('disk is temporarily full')

        with patch('files.views.get_staging_backend') as backend:
            backend.return_value.write.side_effect = accepted_elsewhere
            job, task = create_upload_job(uploaded_file=source, user=self.user, api_key=key,
                channel=self.channel, mime_type='application/octet-stream', idempotency_key=request_key)
        self.assertEqual(job.pk, UploadJob.objects.get().pk)
        self.assertEqual(task.id, 'accepted-task')

    def test_finalization_ack_survives_unlink_failure_and_cleaner_keeps_job(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'receipt.part'
            path.write_bytes(b'data')
            receipt = receipt_for(self.user, self.channel, path, 4, 4)
            with patch('files.views.publish_outbox_entry', return_value=None):
                with patch('core.tasks.os.unlink', side_effect=PermissionError):
                    request = RequestFactory().post('/')
                    request.user = self.user
                    self.assertEqual(complete_resumable_upload(request, receipt.pk).status_code, 202)
            receipt.refresh_from_db()
            job_id = receipt.upload_job_id
            self.assertTrue(path.exists())
            self.assertEqual(cleanup_expired_resumable_uploads()['removed'], 1)
            receipt.refresh_from_db()
            self.assertFalse(path.exists())
            self.assertEqual(receipt.receipt_path, '')
            self.assertEqual(receipt.upload_job_id, job_id)
            self.assertEqual(receipt.status, ResumableUpload.STATUS_COMPLETED)


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL row locks')
@override_settings(UPLOAD_DISK_MIN_FREE_BYTES=1)
class ReceiptRaceTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='receipt-race')
        self.channel = TelegramChannel.objects.create(name='Race', chat_id='-10012')

    def race(self, action):
        start = Barrier(2)

        def participant(index):
            try:
                start.wait(timeout=10)
                return action(index)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(participant, index) for index in range(2)]
            return [future.result(timeout=20) for future in futures]

    @override_settings(UPLOAD_GLOBAL_PENDING_LIMIT=1)
    def test_parallel_admission_cannot_overfill_pending_queue(self):
        from files.views import UploadAdmissionRejected

        owners = (self.user, User.objects.create_user(username='parallel-admission-owner'))

        def admit(index):
            source = SimpleUploadedFile(f'receipt-{index}.bin', b'ab')
            try:
                create_upload_job(uploaded_file=source, user=owners[index], api_key=None,
                                  channel=self.channel, mime_type='application/octet-stream')
            except UploadAdmissionRejected as exc:
                return exc.status
            return 202

        with TemporaryDirectory() as directory, override_settings(UPLOAD_STAGING_DIR=directory):
            with patch('files.views.publish_outbox_entry', return_value=None) as publish:
                self.assertCountEqual(self.race(admit), [202, 429])
                publish.assert_called_once()
            self.assertEqual(len(list(Path(directory).glob('*.ready'))), 1)
            self.assertEqual(UploadJob.objects.count(), 1)

    @override_settings(UPLOAD_USER_ACTIVE_BYTES=5)
    def test_simultaneous_receipts_cannot_both_reserve_the_same_account_capacity(self):
        with TemporaryDirectory() as directory, override_settings(UPLOAD_RESUMABLE_DIR=directory):
            def create(index):
                request = RequestFactory().post('/', {'size_bytes': 4, 'filename': f'{index}.bin'})
                request.user = self.user
                return create_resumable_upload(request).status_code

            with patch('files.views._resumable_channel_for_user', return_value=self.channel):
                self.assertCountEqual(self.race(create), [201, 429])
            self.assertEqual(ResumableUpload.objects.count(), 1)
            self.assertEqual(len(list(Path(directory).iterdir())), 1)

    def test_overlapping_writes_commit_one_chunk_and_conflict_reports_new_offset(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'receipt.part'
            receipt = receipt_for(self.user, self.channel, path, 8)
            contents = (b'aaaa', b'bbbb')

            def send(index):
                request = RequestFactory().patch('/', contents[index],
                    content_type='application/offset+octet-stream', HTTP_UPLOAD_OFFSET='0')
                request.user = self.user
                response = resumable_upload_chunk(request, receipt.pk)
                return response.status_code, response.headers.get('Upload-Offset')

            self.assertCountEqual(self.race(send), [(200, '4'), (409, '4')])
            receipt.refresh_from_db()
            self.assertEqual(receipt.received_size_bytes, 4)
            self.assertIn(path.read_bytes(), contents)

    def test_parallel_completion_acknowledges_one_job_and_keeps_its_receipt(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'receipt.part'
            path.write_bytes(b'data')
            receipt = receipt_for(self.user, self.channel, path, 4, 4)
            opened = Barrier(2)

            def stage(**kwargs):
                opened.wait(timeout=10)
                return create_upload_job(**kwargs)

            def complete(_index):
                request = RequestFactory().post('/')
                request.user = self.user
                return complete_resumable_upload(request, receipt.pk).status_code

            with patch('files.views.create_upload_job', side_effect=stage), patch(
                    'files.views.publish_outbox_entry', return_value=SimpleNamespace(id='known-task')) as publish:
                self.assertCountEqual(self.race(complete), [202, 202])
            self.assertEqual(UploadJob.objects.count(), 1)
            publish.assert_called_once()
            cleanup_expired_resumable_uploads()
            receipt.refresh_from_db()
            self.assertEqual(receipt.upload_job_id, UploadJob.objects.get().pk)
            self.assertEqual(receipt.receipt_path, '')
            self.assertFalse(path.exists())
