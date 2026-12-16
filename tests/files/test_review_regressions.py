import os
import tempfile
from unittest.mock import Mock, patch

from django.test import Client, RequestFactory, TestCase
from core.models import APIKey, StoredFile, TelegramChannel, UploadJob, User
from core.tasks import upload_large_file_task
from files.views import retry_upload_job


class ReviewRegressions(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='review', password='test')
        self.key = APIKey.objects.create(user=self.user, key='sk-review')
        self.channel = TelegramChannel.objects.create(name='review', chat_id='-100999')

    def job(self, status='pending'):
        staged = tempfile.NamedTemporaryFile(delete=False)
        staged.write(b'test')
        staged.close()
        self.addCleanup(lambda: os.path.exists(staged.name) and os.unlink(staged.name))
        return UploadJob.objects.create(user=self.user, api_key=self.key,
            channel=self.channel, staged_path=staged.name, original_filename='a.txt',
            mime_type='text/plain', size_bytes=4, status=status, task_id='review-task')

    def test_inactive_owner_key_rejected(self):
        self.user.is_active = False
        self.user.save()
        self.assertIsNone(APIKey.authenticate('sk-review'))
        self.assertEqual(self.client.get('/files/list/', HTTP_X_API_KEY='sk-review').status_code, 401)

    def test_plaintext_update_is_always_hashed(self):
        self.key.key = 'sk-replaced'
        self.key.save()
        self.key.refresh_from_db()
        self.assertIsNone(self.key.key)
        self.assertEqual(APIKey.authenticate('sk-replaced'), self.key)

    def test_provider_id_collision_does_not_mutate_other_owner(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from files.views import upsert_stored_file_record
        other = User.objects.create_user(username='other', password='test')
        StoredFile.objects.create(file_id='collision', message_id=1,
            original_filename='other.txt', mime_type='text/plain', size_bytes=1,
            uploader=other, channel=self.channel)
        with self.assertRaises(ValueError):
            upsert_stored_file_record(file_id='collision', message_id=2,
                uploaded_file=SimpleUploadedFile('mine.txt', b'x'),
                mime_type='text/plain', file_size=1, user=self.user,
                api_key=self.key, bot=None, channel=self.channel, is_large_file=False)
        stored = StoredFile.objects.get(file_id='collision')
        self.assertEqual(stored.uploader, other)
        self.assertEqual(stored.message_id, 1)

    def test_https_urls_preserve_scheme(self):
        request = RequestFactory().get('/', secure=True)
        self.assertTrue(StoredFile(file_id='x').view_url(request).startswith('https://'))

    @patch(
        'files.views.stream_file_via_user_client',
        return_value=iter([b'<script>alert(1)</script>']),
    )
    def test_html_is_sandboxed_and_downloaded(self, download):
        StoredFile.objects.create(file_id='html', original_filename='evil.html',
            mime_type='text/html', size_bytes=20, uploader=self.user,
            channel=self.channel, message_id=1, is_public=True)
        response = self.client.get('/files/view/html/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertIn('sandbox', response['Content-Security-Policy'])
        self.assertIn('no-store', response['Cache-Control'])

    def test_session_management_does_not_expose_bearer(self):
        from authentication.views import _build_user_sessions
        self.client.force_login(self.user)
        key = self.client.session.session_key
        payload = _build_user_sessions(self.user, key)
        self.assertTrue(payload)
        self.assertNotIn(key, str(payload))

    def test_staff_backup_requires_csrf(self):
        self.user.is_staff = True
        self.user.save()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post('/files/backup/').status_code, 403)

    @patch('files.views.dispatch_upload_job')
    def test_processing_retry_rejected(self, dispatch):
        with self.assertRaises(ValueError):
            retry_upload_job(self.job('processing'))
        dispatch.assert_not_called()

    @patch('core.tasks.upload_file_via_user_client_async')
    def test_duplicate_worker_does_not_upload(self, upload):
        job = self.job('processing')
        self.assertEqual(upload_large_file_task(job.id)['status'], 'ignored')
        upload.assert_not_called()
        self.assertTrue(os.path.exists(job.staged_path))

    @patch('files.views.AsyncResult', side_effect=AssertionError('must not read Redis'))
    def test_pending_status_is_database_only(self, result):
        job = self.job()
        response = self.client.get(f'/files/upload/status/{job.task_id}/', HTTP_X_API_KEY='sk-review')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['is_stuck'])
        result.assert_not_called()

    @patch('files.views.dispatch_upload_job', return_value=Mock(id='new-task'))
    def test_failed_job_retry_retains_bytes(self, dispatch):
        job = self.job('failed')
        retry_upload_job(job)
        job.refresh_from_db()
        self.assertEqual(job.status, 'pending')
        self.assertTrue(os.path.exists(job.staged_path))
