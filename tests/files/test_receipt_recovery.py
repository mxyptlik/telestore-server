from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import ResumableUpload, TelegramChannel, UploadJob, User


@override_settings(UPLOAD_RESUMABLE_CHUNK_MAX_BYTES=1024)
class ReceiptRecoveryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='owner', password='pass')
        self.other = User.objects.create_user(username='other', password='pass')
        self.channel = TelegramChannel.objects.create(name='Channel', chat_id='-1000')
        self.receipt = ResumableUpload.objects.create(user=self.user, channel=self.channel,
            original_filename='hello.txt', mime_type='text/plain', expected_size_bytes=5,
            received_size_bytes=5, receipt_path='unused-completed-receipt.part',
            expires_at=timezone.now() + timedelta(hours=1))
        self.url = f'/files/upload/resumable/{self.receipt.pk}/'
        self.client.force_login(self.user)

    @override_settings(UPLOAD_USER_ACTIVE_BYTES=6)
    def test_receipt_admission_rejects_excess_reserved_bytes(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory, override_settings(UPLOAD_RESUMABLE_DIR=directory):
            with patch('files.views._resumable_channel_for_user', return_value=self.channel):
                response = self.client.post('/files/upload/resumable/',
                    data=json.dumps({'filename': 'another.txt', 'size_bytes': 2}),
                    content_type='application/json')
            self.assertEqual(response.status_code, 429)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_low_disk_rejects_chunk_without_advancing_offset(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace

        with TemporaryDirectory() as directory:
            path = Path(directory) / 'empty.part'
            self.receipt.receipt_path = str(path)
            self.receipt.received_size_bytes = 0
            self.receipt.save()
            with patch('files.views.shutil.disk_usage', return_value=SimpleNamespace(free=0)):
                response = self.client.patch(self.url, b'hello',
                    content_type='application/offset+octet-stream', HTTP_UPLOAD_OFFSET='0')
            self.assertEqual(response.status_code, 507)
            self.receipt.refresh_from_db()
            self.assertEqual(self.receipt.received_size_bytes, 0)
            self.assertFalse(path.exists())

    @override_settings(UPLOAD_RESUMABLE_CHUNK_MAX_BYTES=8 * 1024**2)
    def test_browser_chunk_above_form_memory_limit(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        chunk = b'x' * (8 * 1024**2)
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'chunk.part'
            self.receipt.receipt_path = str(path)
            self.receipt.expected_size_bytes = len(chunk)
            self.receipt.received_size_bytes = 0
            self.receipt.save()
            response = self.client.patch(self.url, chunk, content_type='application/offset+octet-stream',
                                         HTTP_UPLOAD_OFFSET='0')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(path.read_bytes(), chunk)

    def test_receiving_headers_and_expiration(self):
        response = self.client.head(self.url)
        self.assertEqual(response.status_code, 204)
        expected = {'Upload-Offset': '5', 'Upload-Length': '5', 'Upload-Status': 'receiving',
            'Upload-Task-Id': '', 'Upload-Job-Id': '', 'Upload-Chunk-Max-Bytes': '1024',
            'Cache-Control': 'private, no-store'}
        for header, value in expected.items():
            self.assertEqual(response[header], value)
        ResumableUpload.objects.filter(pk=self.receipt.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.head(self.url).status_code, 410)

    def test_late_resume_and_failed_unlink_leave_cleanup_retryable(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from core.tasks import cleanup_expired_resumable_uploads

        with TemporaryDirectory() as directory:
            path = Path(directory) / 'partial'
            path.write_bytes(b'hello')
            self.receipt.receipt_path = str(path)
            self.receipt.expires_at = timezone.now() - timedelta(seconds=1)
            self.receipt.save()
            self.assertEqual(self.client.head(self.url).status_code, 410)
            with patch('core.tasks.os.unlink', side_effect=PermissionError):
                self.assertEqual(cleanup_expired_resumable_uploads()['removed'], 0)
            self.assertTrue(path.exists())
            self.assertEqual(cleanup_expired_resumable_uploads()['removed'], 1)
            self.assertFalse(path.exists())

    @patch('files.views.create_upload_job')
    def test_completed_receipt_recovers_existing_job_without_redispatch(self, create_job):
        job = UploadJob.objects.create(user=self.user, channel=self.channel,
            original_filename='hello.txt', mime_type='text/plain', size_bytes=5,
            staged_path='unused-stage', task_id='durable-task')
        self.receipt.upload_job = job
        self.receipt.status = ResumableUpload.STATUS_COMPLETED
        self.receipt.expires_at = timezone.now() - timedelta(hours=1)
        self.receipt.save()
        response = self.client.head(self.url)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response['Upload-Status'], 'completed')
        self.assertEqual(response['Upload-Task-Id'], 'durable-task')
        self.assertEqual(response['Upload-Job-Id'], str(job.pk))
        repeated = self.client.post(self.url + 'complete/')
        self.assertEqual(repeated.status_code, 202)
        self.assertEqual(repeated.json()['job_id'], job.pk)
        self.assertEqual(repeated.json()['task_id'], 'durable-task')
        create_job.assert_not_called()
        self.assertEqual(UploadJob.objects.count(), 1)
        self.assertEqual(self.client.patch(self.url, b'hello', content_type='application/offset+octet-stream', HTTP_UPLOAD_OFFSET='0').status_code, 409)

    @patch('files.views.create_upload_job')
    def test_head_recovers_unlinked_accepted_job_even_after_receipt_expiry(self, create_job):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from core.tasks import cleanup_expired_resumable_uploads

        job = UploadJob.objects.create(user=self.user, channel=self.channel,
            original_filename='hello.txt', mime_type='text/plain', size_bytes=5,
            staged_path='accepted-stage', task_id='accepted-task', idempotency_key=f'resumable:{self.receipt.pk}')
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'receipt.part'
            path.write_bytes(b'hello')
            self.receipt.status = ResumableUpload.STATUS_FINALIZING
            self.receipt.expires_at = timezone.now() - timedelta(hours=1)
            self.receipt.receipt_path = str(path)
            self.receipt.save(update_fields=['status', 'expires_at', 'receipt_path'])

            response = self.client.head(self.url)
            self.assertEqual(response.status_code, 204)
            self.assertEqual(response['Upload-Status'], 'completed')
            self.assertEqual(response['Upload-Task-Id'], job.task_id)
            self.receipt.refresh_from_db()
            self.assertEqual(self.receipt.upload_job_id, job.pk)
            self.assertEqual(cleanup_expired_resumable_uploads()['removed'], 1)
            self.assertFalse(path.exists())
            self.receipt.refresh_from_db()
            self.assertEqual(self.receipt.receipt_path, '')
            self.assertEqual(self.receipt.upload_job_id, job.pk)
        create_job.assert_not_called()

    @patch('files.views.create_upload_job')
    def test_completion_recovers_unlinked_accepted_job_without_receipt_bytes(self, create_job):
        job = UploadJob.objects.create(user=self.user, channel=self.channel,
            original_filename='hello.txt', mime_type='text/plain', size_bytes=5,
            staged_path='accepted-stage', task_id='accepted-task', idempotency_key=f'resumable:{self.receipt.pk}')
        self.receipt.status = ResumableUpload.STATUS_EXPIRED
        self.receipt.expires_at = timezone.now() - timedelta(hours=1)
        self.receipt.receipt_path = ''
        self.receipt.save(update_fields=['status', 'expires_at', 'receipt_path'])

        response = self.client.post(self.url + 'complete/')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()['job_id'], job.pk)
        self.assertEqual(response.json()['task_id'], job.task_id)
        self.receipt.refresh_from_db()
        self.assertEqual(self.receipt.status, ResumableUpload.STATUS_COMPLETED)
        create_job.assert_not_called()

    def test_head_repairs_a_linked_job_with_a_stale_expired_status(self):
        job = UploadJob.objects.create(user=self.user, channel=self.channel,
            original_filename='hello.txt', mime_type='text/plain', size_bytes=5,
            staged_path='accepted-stage', task_id='accepted-task')
        self.receipt.upload_job = job
        self.receipt.status = ResumableUpload.STATUS_EXPIRED
        self.receipt.expires_at = timezone.now() - timedelta(hours=1)
        self.receipt.save(update_fields=['upload_job', 'status', 'expires_at'])

        response = self.client.head(self.url)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response['Upload-Status'], 'completed')
        self.assertEqual(response['Upload-Task-Id'], job.task_id)
        self.receipt.refresh_from_db()
        self.assertEqual(self.receipt.status, ResumableUpload.STATUS_COMPLETED)

    def test_other_owner_cannot_discover_receipt_or_job_headers(self):
        self.client.force_login(self.other)
        response = self.client.head(self.url)
        self.assertEqual(response.status_code, 404)
        self.assertNotIn('Upload-Job-Id', response)
        self.assertEqual(self.client.post(self.url + 'complete/').status_code, 404)
