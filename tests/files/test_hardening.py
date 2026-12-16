import os
import tempfile
import json
from io import StringIO
from urllib.parse import urlparse
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta

from core.models import APIKey, Bot, DiningRoom, DiningRoomMember, StoredFile, TelegramChannel, UploadJob, StagedObject
from core.tasks import dispatch_upload_job, upload_bot_file_task, upload_large_file_task


User = get_user_model()


class HardeningTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="user@example.com",
            email="user@example.com",
            password="StrongPass123!",
        )
        self.other_user = User.objects.create_user(
            username="other@example.com",
            email="other@example.com",
            password="StrongPass123!",
        )
        self.raw_key = "sk-hardening-test-key"
        self.api_key = APIKey.objects.create(user=self.user, key=self.raw_key, name="test")
        self.channel = TelegramChannel.objects.create(name="chan", chat_id="-10012345")
        self.room = DiningRoom.objects.create(name="room", current_channel=self.channel)
        DiningRoomMember.objects.create(user=self.user, dining_room=self.room)
        self.bot = Bot.objects.create(name="bot", token="123:abc", username="botuser")
        self.client = Client()

    def test_api_key_is_hashed_and_authenticates(self):
        self.api_key.refresh_from_db()
        self.assertIsNone(self.api_key.key)
        self.assertTrue(self.api_key.key_hash)
        self.assertEqual(APIKey.authenticate(self.raw_key), self.api_key)

    def test_api_key_list_never_returns_raw_key(self):
        self.client.login(username="user@example.com", password="StrongPass123!")
        response = self.client.get("/api-keys/json/")
        self.assertEqual(response.status_code, 200)
        key_payload = response.json()["api_keys"][0]
        self.assertNotIn("key", key_payload)
        self.assertIn("masked_key", key_payload)
        self.assertEqual(key_payload["last_four"], self.raw_key[-4:])

    def test_generate_key_returns_raw_key_once(self):
        self.client.login(username="user@example.com", password="StrongPass123!")
        response = self.client.post("/api-key/generate/", {"keyName": "new"})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("key", payload)
        self.assertIn("masked_key", payload)

        list_response = self.client.get("/api-keys/json/")
        self.assertEqual(list_response.status_code, 200)
        for key_payload in list_response.json()["api_keys"]:
            self.assertNotIn("key", key_payload)

    @override_settings(UPLOAD_DIRECT_ENABLED=True)
    @patch("files.views.upload_file_with_bot_pool")
    def test_hashed_api_key_upload_list_delete(self, mock_upload):
        mock_upload.return_value = ("file123", 99, self.bot)
        upload = SimpleUploadedFile("hello.txt", b"hello", content_type="text/plain")

        upload_response = self.client.post(
            "/files/upload/?direct=true",
            {"file": upload},
            HTTP_X_API_KEY=self.raw_key,
        )
        self.assertEqual(upload_response.status_code, 200)

        list_response = self.client.get("/files/list/", HTTP_X_API_KEY=self.raw_key)
        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(json.loads(b''.join(list_response.streaming_content))["files"][0]["file_id"], "file123")

        with patch("files.views.delete_message_via_bot"):
            delete_response = self.client.delete("/files/delete/file123/", HTTP_X_API_KEY=self.raw_key)
        self.assertEqual(delete_response.status_code, 200)

    def test_invalid_api_key_is_rejected(self):
        upload = SimpleUploadedFile("hello.txt", b"hello", content_type="text/plain")
        response = self.client.post("/files/upload/", {"file": upload}, HTTP_X_API_KEY="sk-invalid")
        self.assertEqual(response.status_code, 401)

    @override_settings(UPLOAD_DIRECT_ENABLED=True, UPLOAD_DIRECT_MAX_BYTES=1024)
    @patch('files.views.upload_file_with_bot_pool')
    def test_explicit_direct_upload_overrides_async_for_small_file(self, upload):
        upload.return_value = ('direct-file', 42, self.bot)
        response = self.client.post(
            '/files/upload/?async=true&direct=true',
            {'file': SimpleUploadedFile('direct.txt', b'hello', content_type='text/plain')},
            HTTP_X_API_KEY=self.raw_key,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'success')
        self.assertEqual(response.json()['file_id'], 'direct-file')

    @override_settings(UPLOAD_RESUMABLE_DIR=tempfile.gettempdir(), UPLOAD_STAGING_DIR=tempfile.gettempdir())
    @patch('files.views.dispatch_upload_job')
    def test_session_resumable_upload_recovers_offset_and_finalizes(self, dispatch):
        dispatch.return_value = Mock(id='resumable-task')
        self.client.login(username='user@example.com', password='StrongPass123!')
        created = self.client.post(
            '/files/upload/resumable/', data=json.dumps({
                'filename': 'resumable.txt', 'size_bytes': 5, 'mime_type': 'text/plain',
            }), content_type='application/json', HTTP_X_CSRFTOKEN='test',
        )
        self.assertEqual(created.status_code, 201)
        upload_id = created.json()['upload_id']

        chunk = self.client.patch(
            f'/files/upload/resumable/{upload_id}/', data=b'hello',
            content_type='application/offset+octet-stream', HTTP_UPLOAD_OFFSET='0', HTTP_X_CSRFTOKEN='test',
        )
        self.assertEqual(chunk.status_code, 200)
        self.assertEqual(chunk.json()['offset'], 5)
        mismatch = self.client.patch(
            f'/files/upload/resumable/{upload_id}/', data=b'x',
            content_type='application/offset+octet-stream', HTTP_UPLOAD_OFFSET='0', HTTP_X_CSRFTOKEN='test',
        )
        self.assertEqual(mismatch.status_code, 409)
        self.assertEqual(mismatch.json()['offset'], 5)

        completed = self.client.post(f'/files/upload/resumable/{upload_id}/complete/', HTTP_X_CSRFTOKEN='test')
        self.assertEqual(completed.status_code, 202)
        self.assertEqual(completed.json()['task_id'], 'resumable-task')
        repeated = self.client.post(f'/files/upload/resumable/{upload_id}/complete/', HTTP_X_CSRFTOKEN='test')
        self.assertEqual(repeated.status_code, 202)
        self.assertEqual(repeated.json()['task_id'], 'resumable-task')
        self.assertEqual(dispatch.call_count, 1)

    @override_settings(UPLOAD_RESUMABLE_DIR=tempfile.gettempdir())
    def test_cleanup_expired_resumable_upload_removes_partial_bytes(self):
        from core.models import ResumableUpload
        from core.tasks import cleanup_expired_resumable_uploads

        fd, path = tempfile.mkstemp(prefix='telestore-expired-', suffix='.part')
        os.close(fd)
        receipt = ResumableUpload.objects.create(
            user=self.user, channel=self.channel, original_filename='expired.txt',
            mime_type='text/plain', expected_size_bytes=1, receipt_path=path,
            expires_at=timezone.now() - timedelta(seconds=1),
        )
        self.assertEqual(cleanup_expired_resumable_uploads(), {'expired': 1, 'removed': 1})
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, ResumableUpload.STATUS_EXPIRED)
        self.assertFalse(os.path.exists(path))

    @override_settings(UPLOAD_STAGING_BACKEND='s3')
    @patch('files.views.publish_outbox_entry')
    @patch('files.views.get_staging_backend')
    def test_s3_upload_job_records_s3_backend(self, get_backend, publish):
        from pathlib import Path
        from types import SimpleNamespace
        from files.views import create_upload_job

        backend = Mock()
        backend.write.return_value = SimpleNamespace(
            key='telestore/staging/object.ready', path=Path('telestore/staging/object.ready'),
            size_bytes=5, sha256='a' * 64,
        )
        get_backend.return_value = backend
        publish.return_value = None

        job, _task = create_upload_job(
            uploaded_file=SimpleUploadedFile('s3.txt', b'hello'), user=self.user,
            api_key=self.api_key, channel=self.channel, mime_type='text/plain',
        )

        self.assertEqual(_task.id, job.task_id)
        from files.views import retained_staging_exists
        self.assertTrue(retained_staging_exists(job))
        backend.stat.assert_called_once_with(job.staged_object.object_key)
        self.assertEqual(job.staged_object.backend_kind, StagedObject.BACKEND_S3)
        self.assertEqual(job.storage_receipt['backend'], StagedObject.BACKEND_S3)

    @override_settings(UPLOAD_STAGING_DIR=tempfile.gettempdir())
    @patch("files.views.dispatch_upload_job")
    def test_large_upload_creates_job_and_preserves_staged_file(self, mock_dispatch):
        mock_task = Mock(id="task-123")
        mock_dispatch.return_value = mock_task
        upload = SimpleUploadedFile("large.bin", b"x" * (51 * 1024 * 1024), content_type="application/octet-stream")

        response = self.client.post(
            "/files/upload/",
            {"file": upload},
            HTTP_X_API_KEY=self.raw_key,
        )
        self.assertEqual(response.status_code, 202)
        payload = response.json()
        upload_job = UploadJob.objects.get(id=payload["upload_id"])
        self.assertEqual(upload_job.task_id, "task-123")
        self.assertTrue(os.path.exists(upload_job.staged_path))
        os.unlink(upload_job.staged_path)

    @override_settings(UPLOAD_STAGING_DIR=tempfile.gettempdir())
    @patch("files.views.dispatch_upload_job")
    def test_api_upload_defaults_to_pending_for_small_file(self, mock_dispatch):
        mock_task = Mock(id="task-small")
        mock_dispatch.return_value = mock_task
        upload = SimpleUploadedFile("small.txt", b"hello", content_type="text/plain")

        response = self.client.post(
            "/files/upload/",
            {"file": upload},
            HTTP_X_API_KEY=self.raw_key,
        )
        self.assertEqual(response.status_code, 202)
        payload = response.json()
        self.assertEqual(payload["status"], "pending")
        self.assertEqual(payload["task_id"], "task-small")
        upload_job = UploadJob.objects.get(id=payload["upload_id"])
        self.assertTrue(os.path.exists(upload_job.staged_path))
        os.unlink(upload_job.staged_path)

    @override_settings(UPLOAD_STAGING_DIR=tempfile.gettempdir())
    @patch("files.views.dispatch_upload_job")
    def test_session_upload_returns_pending_for_small_file(self, mock_dispatch):
        mock_task = Mock(id="task-session")
        mock_dispatch.return_value = mock_task
        self.client.login(username="user@example.com", password="StrongPass123!")
        upload = SimpleUploadedFile("small.txt", b"hello", content_type="text/plain")

        response = self.client.post("/files/upload/session/", {"file": upload})
        self.assertEqual(response.status_code, 202)
        payload = response.json()
        self.assertEqual(payload["status"], "pending")
        self.assertEqual(payload["task_id"], "task-session")
        upload_job = UploadJob.objects.get(id=payload["upload_id"])
        self.assertTrue(os.path.exists(upload_job.staged_path))
        os.unlink(upload_job.staged_path)

    @override_settings(UPLOAD_STAGING_DIR=tempfile.gettempdir())
    @patch("files.views.dispatch_upload_job")
    @patch("files.views.upload_small_file_immediately")
    def test_session_upload_retains_job_when_dispatch_fails(self, mock_small_upload, mock_dispatch):
        mock_dispatch.side_effect = RuntimeError("redis unavailable")
        stored_file = StoredFile.objects.create(
            file_id="inline-fallback-file",
            message_id=123,
            original_filename="small.txt",
            mime_type="text/plain",
            size_bytes=5,
            uploader=self.user,
            channel=self.channel,
            is_large_file=False,
        )
        mock_small_upload.return_value = (stored_file, True)
        self.client.login(username="user@example.com", password="StrongPass123!")
        upload = SimpleUploadedFile("small.txt", b"hello", content_type="text/plain")

        response = self.client.post("/files/upload/session/", {"file": upload})

        # The staged job and durable outbox survive an uncertain broker result.
        # Returning its operation identifier lets the dashboard continue polling
        # while the outbox publisher retries publication.
        self.assertEqual(response.status_code, 202)
        mock_small_upload.assert_not_called()
        upload_job = UploadJob.objects.latest("id")
        self.assertEqual(upload_job.status, UploadJob.STATUS_PENDING)
        self.assertTrue(os.path.exists(upload_job.staged_path))
        os.unlink(upload_job.staged_path)

    @patch("files.views.AsyncResult")
    def test_upload_status_survives_celery_result_backend_failure(self, mock_async_result):
        mock_async_result.side_effect = RuntimeError("redis read failed")
        job = UploadJob.objects.create(
            user=self.user,
            api_key=self.api_key,
            original_filename="small.txt",
            mime_type="text/plain",
            size_bytes=5,
            staged_path="missing",
            channel=self.channel,
            task_id="task-redis-down",
        )

        response = self.client.get("/files/upload/status/task-redis-down/", HTTP_X_API_KEY=self.raw_key)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], UploadJob.STATUS_PENDING)
        mock_async_result.assert_not_called()
        self.assertNotIn("celery_error", payload)
        self.assertEqual(payload["upload_id"], job.id)

    @override_settings(UPLOAD_PENDING_STUCK_SECONDS=0)
    @patch("files.views.AsyncResult")
    def test_upload_status_flags_stuck_pending_job(self, mock_async_result):
        mock_async_result.return_value.status = "PENDING"
        UploadJob.objects.create(
            user=self.user,
            api_key=self.api_key,
            original_filename="small.txt",
            mime_type="text/plain",
            size_bytes=5,
            staged_path="missing",
            channel=self.channel,
            task_id="task-stuck",
        )

        response = self.client.get("/files/upload/status/task-stuck/", HTTP_X_API_KEY=self.raw_key)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], UploadJob.STATUS_PENDING)
        self.assertTrue(payload["is_stuck"])
        self.assertIn("longer than expected", payload["message"])

    def test_upload_status_rejects_unrelated_user(self):
        job = UploadJob.objects.create(
            user=self.user,
            original_filename="large.bin",
            mime_type="application/octet-stream",
            size_bytes=10,
            staged_path="missing",
            channel=self.channel,
            task_id="task-123",
        )
        other_key = APIKey.objects.create(user=self.other_user, key="sk-other-key")
        response = self.client.get("/files/upload/status/task-123/", HTTP_X_API_KEY="sk-other-key")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(job.status, UploadJob.STATUS_PENDING)

    def test_backup_endpoint_rejects_anonymous_request(self):
        response = self.client.post("/files/backup/")
        self.assertEqual(response.status_code, 403)

    @override_settings(INTERNAL_BACKUP_TOKEN="test-internal-token")
    def test_backup_endpoint_accepts_internal_token(self):
        response = self.client.post("/files/backup/", HTTP_X_INTERNAL_TOKEN="test-internal-token")
        self.assertEqual(response.status_code, 202)
        self.assertIn('run_id', response.json())

    def make_user_client_file(self, file_id="private-file"):
        return StoredFile.objects.create(
            file_id=file_id,
            message_id=10,
            original_filename="secret.txt",
            mime_type="text/plain",
            size_bytes=6,
            uploader=self.user,
            bot=None,
            channel=self.channel,
            is_large_file=True,
        )

    def test_private_file_rejects_anonymous_download(self):
        stored = self.make_user_client_file()
        response = self.client.get(f"/files/download/{stored.file_id}/")
        self.assertEqual(response.status_code, 403)

    @patch("files.views.stream_file_via_user_client", return_value=iter([b"secret"]))
    def test_private_file_allows_owner_api_key_download(self, _mock_download):
        stored = self.make_user_client_file()
        response = self.client.get(f"/files/download/{stored.file_id}/", HTTP_X_API_KEY=self.raw_key)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"secret")

    @patch("files.views.stream_file_via_user_client", return_value=iter([b"secret"]))
    def test_public_file_without_expiry_allows_plain_anonymous_download(self, _mock_download):
        stored = self.make_user_client_file("public-file")
        share_response = self.client.post(
            f"/files/share/{stored.file_id}/",
            {"is_public": "true"},
            HTTP_X_API_KEY=self.raw_key,
        )
        self.assertEqual(share_response.status_code, 200)
        payload = share_response.json()
        self.assertTrue(payload["is_public"])
        self.assertIsNone(payload["public_expires_at"])

        response = self.client.get(f"/files/download/{stored.file_id}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"secret")

    @patch("files.views.stream_file_via_user_client", return_value=iter([b"secret"]))
    def test_expiring_public_file_requires_signed_link_and_can_be_revoked(self, _mock_download):
        stored = self.make_user_client_file("expiring-file")
        share_response = self.client.post(
            f"/files/share/{stored.file_id}/",
            {"is_public": "true", "expires_in_seconds": "3600"},
            HTTP_X_API_KEY=self.raw_key,
        )
        self.assertEqual(share_response.status_code, 200)
        share_url = share_response.json()["share_download_url"]
        self.assertIn("token=", share_url)

        plain_response = self.client.get(f"/files/download/{stored.file_id}/")
        self.assertEqual(plain_response.status_code, 403)

        signed_path = urlparse(share_url).path + "?" + urlparse(share_url).query
        signed_response = self.client.get(signed_path)
        self.assertEqual(signed_response.status_code, 200)
        self.assertEqual(b"".join(signed_response.streaming_content), b"secret")

        revoke_response = self.client.post(
            f"/files/share/{stored.file_id}/",
            {"is_public": "false"},
            HTTP_X_API_KEY=self.raw_key,
        )
        self.assertEqual(revoke_response.status_code, 200)
        revoked_response = self.client.get(signed_path)
        self.assertEqual(revoked_response.status_code, 403)

    def test_share_endpoint_rejects_non_owner_api_key(self):
        stored = self.make_user_client_file("other-share")
        other_key = APIKey.objects.create(user=self.other_user, key="sk-not-owner")
        response = self.client.post(
            f"/files/share/{stored.file_id}/",
            {"is_public": "true"},
            HTTP_X_API_KEY="sk-not-owner",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(other_key.user, self.other_user)


class UploadLargeFileTaskTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="task@example.com", password="pass")
        self.channel = TelegramChannel.objects.create(name="chan", chat_id="-100999")

    def _make_job(self):
        temp_file = tempfile.NamedTemporaryFile(delete=False)
        temp_file.write(b"large")
        temp_file.close()
        job = UploadJob.objects.create(
            user=self.user,
            original_filename="large.bin",
            mime_type="application/octet-stream",
            size_bytes=5,
            staged_path=temp_file.name,
            channel=self.channel,
            task_id="task-id",
        )
        return job

    def _make_job_with_size(self, size_bytes):
        job = self._make_job()
        job.size_bytes = size_bytes
        job.save(update_fields=["size_bytes"])
        return job

    @patch("core.tasks.upload_bot_file_task.apply_async")
    @patch("core.tasks.upload_large_file_task.apply_async")
    def test_dispatch_routes_small_files_to_bot_task(self, mock_large_delay, mock_bot_delay):
        mock_bot_delay.return_value = Mock(id="bot-task")
        job = self._make_job_with_size(5)

        task = dispatch_upload_job(job)

        self.assertEqual(task.id, "bot-task")
        mock_bot_delay.assert_called_once_with(args=[job.id], task_id=job.task_id)
        mock_large_delay.assert_not_called()
        if os.path.exists(job.staged_path):
            os.unlink(job.staged_path)

    @patch("core.tasks.upload_bot_file_task.apply_async")
    @patch("core.tasks.upload_large_file_task.apply_async")
    def test_dispatch_routes_large_files_to_existing_large_task(self, mock_large_delay, mock_bot_delay):
        mock_large_delay.return_value = Mock(id="large-task")
        job = self._make_job_with_size(51 * 1024 * 1024)

        task = dispatch_upload_job(job)

        self.assertEqual(task.id, "large-task")
        mock_large_delay.assert_called_once_with(
            args=[job.id], task_id=job.task_id, queue='telegram-session',
        )
        mock_bot_delay.assert_not_called()
        if os.path.exists(job.staged_path):
            os.unlink(job.staged_path)

    @patch("core.tasks.upload_file_via_owned_session_async")
    def test_celery_success_creates_file_marks_success_and_removes_stage(self, mock_upload):
        async def fake_upload(*args, **kwargs):
            return "file-large", "123"

        mock_upload.side_effect = fake_upload
        job = self._make_job()
        upload_large_file_task(job.id)

        job.refresh_from_db()
        self.assertEqual(job.status, UploadJob.STATUS_SUCCESS)
        self.assertEqual(job.stored_file.file_id, "file-large")
        self.assertFalse(os.path.exists(job.staged_path))

    @patch("core.tasks.upload_file_via_owned_session_async")
    def test_celery_failure_marks_failed_and_retains_stage(self, mock_upload):
        async def fake_upload(*args, **kwargs):
            raise RuntimeError("telegram failed")

        mock_upload.side_effect = fake_upload
        job = self._make_job()
        with self.assertRaises(RuntimeError):
            upload_large_file_task(job.id)

        job.refresh_from_db()
        self.assertEqual(job.status, UploadJob.STATUS_FAILED)
        self.assertIn("retained", job.error_message)
        self.assertTrue(os.path.exists(job.staged_path))
        os.unlink(job.staged_path)

    @patch("core.tasks.upload_file_with_bot_pool")
    def test_bot_task_success_creates_file_marks_success_and_removes_stage(self, mock_upload):
        mock_upload.return_value = ("bot-file", 456, Bot.objects.create(name="bot", token="1:x", username="botx"))
        job = self._make_job()

        upload_bot_file_task(job.id)

        job.refresh_from_db()
        self.assertEqual(job.status, UploadJob.STATUS_SUCCESS)
        self.assertEqual(job.stored_file.file_id, "bot-file")
        self.assertFalse(os.path.exists(job.staged_path))

    @patch("core.tasks.upload_file_via_user_client_async")
    @patch("core.tasks.upload_file_with_bot_pool")
    def test_bot_task_falls_back_to_user_client_when_pool_fails(self, mock_bot_upload, mock_user_upload):
        mock_bot_upload.side_effect = RuntimeError("all bots unavailable")

        async def fake_user_upload(*args, **kwargs):
            return "fallback-file", "789"

        mock_user_upload.side_effect = fake_user_upload
        job = self._make_job()

        upload_bot_file_task(job.id)

        job.refresh_from_db()
        self.assertEqual(job.status, UploadJob.STATUS_SUCCESS)
        self.assertEqual(job.stored_file.file_id, "fallback-file")
        self.assertIsNone(job.stored_file.bot)
        self.assertFalse(os.path.exists(job.staged_path))

    @patch("core.management.commands.requeue_upload_jobs.retry_upload_job")
    def test_requeue_upload_jobs_dispatches_failed_staged_job(self, mock_retry):
        mock_retry.return_value = Mock(id="requeued-task")
        job = self._make_job()
        job.status = UploadJob.STATUS_FAILED
        job.error_message = "old failure"
        job.save(update_fields=["status", "error_message"])

        output = StringIO()
        call_command("requeue_upload_jobs", stdout=output)

        job.refresh_from_db()
        mock_retry.assert_called_once_with(job)
        self.assertIn("Requeued job", output.getvalue())
        if os.path.exists(job.staged_path):
            os.unlink(job.staged_path)

    @patch("core.management.commands.requeue_upload_jobs.retry_upload_job")
    def test_requeue_upload_jobs_skips_missing_staged_file(self, mock_retry):
        job = UploadJob.objects.create(
            user=self.user,
            original_filename="missing.bin",
            mime_type="application/octet-stream",
            size_bytes=5,
            staged_path=os.path.join(tempfile.gettempdir(), "telestore-missing-stage.bin"),
            channel=self.channel,
            status=UploadJob.STATUS_FAILED,
        )

        output = StringIO()
        call_command("requeue_upload_jobs", stdout=output)

        job.refresh_from_db()
        self.assertEqual(job.status, UploadJob.STATUS_FAILED)
        mock_retry.assert_not_called()
        self.assertIn("staged file is missing", output.getvalue())
