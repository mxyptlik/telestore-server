import json

from django.test import TestCase, Client, override_settings
from django.core.files.uploadedfile import SimpleUploadedFile
from unittest.mock import patch

from core.models import (
	User,
	APIKey,
	TelegramChannel,
	DiningRoom,
	DiningRoomMember,
	Bot,
	StoredFile,
)
from core.telegram_utils import ChatNotFoundError


@override_settings(UPLOAD_DIRECT_ENABLED=True)
class UploadAndDownloadTests(TestCase):
	def setUp(self):
		self.user = User.objects.create_user(username="user@example.com", password="pass")
		self.raw_api_key = "sk-aaaaaaaaaaaaabcd"
		self.api_key = APIKey.objects.create(user=self.user, key=self.raw_api_key)
		self.channel = TelegramChannel.objects.create(name="chan", chat_id="-10012345")
		self.dining_room = DiningRoom.objects.create(name="room", current_channel=self.channel)
		DiningRoomMember.objects.create(user=self.user, dining_room=self.dining_room)
		self.bot = Bot.objects.create(name="bot", token="123:abc", username="botuser")
		self.client = Client()

	def test_paginated_sdk_listing(self):
		for index in range(2):
			StoredFile.objects.create(file_id=str(index), uploader=self.user, channel=self.channel,
				original_filename='sample', size_bytes=2)
		page = self.client.get('/files/list/', {'limit': 1}, **self._headers()).json()
		last = self.client.get('/files/list/', {'limit': 1, 'cursor': page['next_cursor']}, **self._headers()).json()
		self.assertEqual([page['files'][0]['file_id'], last['files'][0]['file_id']], ['1', '0'])
		self.assertFalse(last['has_more'])

	@patch("files.views.upload_file_via_user_client")
	@patch("files.views.upload_file_with_bot_pool")
	def test_ambiguous_direct_upload_never_resends(self, bot, fallback):
		from core.telegram_utils import TelegramSendOutcomeUnknown
		bot.side_effect = TelegramSendOutcomeUnknown('private provider details')
		response = self.client.post('/files/upload/?direct=true', {'file': SimpleUploadedFile('x', b'x')}, **self._headers())
		self.assertGreaterEqual(response.status_code, 500)
		self.assertNotContains(response, 'private provider details', status_code=500)
		fallback.assert_not_called()

	def _headers(self):
		return {"HTTP_X_API_KEY": self.raw_api_key}

	@override_settings(UPLOAD_MAX_FILE_BYTES=2)
	@patch('files.views.create_upload_job')
	def test_both_multipart_routes_enforce_the_deployment_limit_before_staging(self, stage):
		self.client.force_login(self.user)
		session = self.client.get('/auth/session/').json()
		self.assertEqual(session['upload_max_file_bytes'], 2)
		for route, headers in (('/files/upload/', self._headers()), ('/files/upload/session/', {})):
			for data, code in ((b'', 'file_empty'), (b'abc', 'file_size_limit')):
				with self.subTest(route=route, code=code):
					response = self.client.post(route, {'file': SimpleUploadedFile('x.bin', data)}, **headers)
					self.assertEqual(response.status_code, 400)
					self.assertEqual(response.json()['code'], code)
					if data:
						self.assertEqual(response.json()['max_file_bytes'], 2)
		stage.assert_not_called()

	@patch('files.views.create_upload_job')
	def test_upload_limit_advertised_to_browser_matches_worker_capacity(self, stage):
		self.client.force_login(self.user)
		with self.settings(UPLOAD_MAX_FILE_BYTES=10, UPLOAD_USER_ACTIVE_BYTES=9,
		                   UPLOAD_GLOBAL_ACTIVE_BYTES=8, UPLOAD_SCRATCH_MAX_BYTES=7):
			for backend, limit in (('filesystem', 8), ('s3', 7)):
				with self.subTest(backend=backend), self.settings(UPLOAD_STAGING_BACKEND=backend):
					self.assertEqual(self.client.get('/auth/session/').json()['upload_max_file_bytes'], limit)
					response = self.client.post('/files/upload/', {
						'file': SimpleUploadedFile('x.bin', b'a' * (limit + 1))
					}, **self._headers())
					self.assertEqual(response.status_code, 400)
					self.assertEqual(response.json()['max_file_bytes'], limit)
		stage.assert_not_called()

	@patch('files.views.publish_outbox_entry', return_value=None)
	def test_lowering_capacity_keeps_idempotent_replay_of_accepted_upload(self, publish):
		headers = {**self._headers(), 'HTTP_IDEMPOTENCY_KEY': '1ed5eede-ca30-492e-8f91-577d8b0fb2bd'}

		def send(data):
			return self.client.post('/files/upload/', {'file': SimpleUploadedFile('x.bin', data)}, **headers)

		accepted = send(b'abc')
		self.assertEqual(accepted.status_code, 202)
		with self.settings(UPLOAD_GLOBAL_ACTIVE_BYTES=2):
			replayed = send(b'abc')
			self.assertEqual(replayed.status_code, 202)
			self.assertEqual(replayed.json()['task_id'], accepted.json()['task_id'])
			self.assertEqual(send(b'xyz').status_code, 409)
		publish.assert_called_once()

	@override_settings(UPLOAD_STAGING_MAX_BYTES=3, UPLOAD_GLOBAL_PENDING_LIMIT=2)
	@patch('files.views.publish_outbox_entry', return_value=None)
	def test_full_durable_staging_rejects_new_job_without_dispatching(self, publish):
		from core.models import StagedObject, UploadJob

		for expected in (202, 507):
			response = self.client.post('/files/upload/', {
				'file': SimpleUploadedFile('x.bin', b'ab')
			}, **self._headers())
			self.assertEqual(response.status_code, expected)
		self.assertEqual(UploadJob.objects.count(), 1)
		self.assertEqual(StagedObject.objects.count(), 1)
		publish.assert_called_once()

	@patch('files.views.dispatch_upload_job')
	def test_idempotency_key_stages_once_and_rejects_different_content(self, dispatch):
		from unittest.mock import Mock
		dispatch.return_value = Mock(id='accepted-upload')
		headers = {**self._headers(), 'HTTP_IDEMPOTENCY_KEY': '1ed5eede-ca30-492e-8f91-577d8b0fb2bd'}

		def send(data):
			return self.client.post('/files/upload/', {'file': SimpleUploadedFile('data.bin', data)}, **headers)

		first = send(b'one')
		self.assertEqual(first.status_code, 202)
		replayed = send(b'one')
		self.assertEqual(replayed.status_code, 202)
		self.assertEqual(replayed.json()['upload_id'], first.json()['upload_id'])
		self.assertEqual(send(b'two').status_code, 409)
		status_url = '/files/upload/requests/' + headers['HTTP_IDEMPOTENCY_KEY'] + '/'
		self.assertEqual(self.client.get(status_url, **self._headers()).json()['upload_id'],
			first.json()['upload_id'])
		APIKey.objects.create(user=self.user, key='another-test-key')
		self.assertEqual(self.client.get(status_url, HTTP_X_API_KEY='another-test-key').status_code, 404)
		dispatch.assert_called_once()

	@patch("files.views.ensure_bot_in_channel")
	@patch("files.views.upload_file_with_bot_pool")
	def test_upload_is_idempotent_when_file_id_repeats(self, mock_upload, mock_ensure):
		mock_upload.return_value = ("file123", 99, self.bot)

		file_obj1 = SimpleUploadedFile("hello.txt", b"hi", content_type="text/plain")
		resp1 = self.client.post("/files/upload/?direct=true", {"file": file_obj1}, **self._headers())
		self.assertEqual(resp1.status_code, 200)
		self.assertEqual(StoredFile.objects.count(), 1)

		file_obj2 = SimpleUploadedFile("hello.txt", b"hi", content_type="text/plain")
		resp2 = self.client.post("/files/upload/?direct=true", {"file": file_obj2}, **self._headers())
		self.assertEqual(resp2.status_code, 200)
		self.assertEqual(StoredFile.objects.count(), 1)
		self.assertTrue(resp2.json().get("existing"))
		stored = StoredFile.objects.get(file_id="file123")
		self.assertEqual(stored.api_key, self.api_key)

	@patch("files.views.upload_file_via_user_client", side_effect=ChatNotFoundError("chat not found"))
	@patch("files.views.upload_file_with_bot_pool")
	def test_upload_returns_400_on_chat_not_found(self, mock_upload, mock_ensure):
		mock_upload.side_effect = ChatNotFoundError("chat not found")

		file_obj = SimpleUploadedFile("hello.txt", b"hi", content_type="text/plain")
		resp = self.client.post("/files/upload/?direct=true", {"file": file_obj}, **self._headers())

		self.assertEqual(resp.status_code, 400)
		self.assertIn("chat not found", resp.json().get("error", "").lower())

	@patch("files.views.ensure_bot_in_channel")
	@patch("files.views.upload_file_with_bot_pool")
	def test_list_returns_only_user_files_and_masks_key(self, mock_upload, mock_ensure):
		mock_upload.return_value = ("file123", 99, self.bot)

		file_obj = SimpleUploadedFile("hello.txt", b"hi", content_type="text/plain")
		self.client.post("/files/upload/?direct=true", {"file": file_obj}, **self._headers())

		other_user = User.objects.create_user(username="other@example.com", password="pass")
		other_key = APIKey.objects.create(user=other_user, key="sk-zzzzzzzzzzzz1234")
		StoredFile.objects.create(
			file_id="other-file",
			message_id=1,
			original_filename="o.txt",
			mime_type="text/plain",
			size_bytes=2,
			uploader=other_user,
			bot=self.bot,
			channel=self.channel,
			api_key=other_key,
		)

		resp = self.client.get("/files/list/", **self._headers())
		self.assertEqual(resp.status_code, 200)
		self.assertTrue(resp.streaming)
		files = json.loads(b''.join(resp.streaming_content))["files"]
		self.assertEqual(len(files), 1)
		self.assertEqual(files[0]["file_id"], "file123")
		self.assertTrue(files[0]["api_key_masked"].endswith("abcd"))

	@patch("files.views.requests.get")
	@patch("files.views.get_file_from_telegram")
	def test_download_returns_bytes_not_url_string(self, mock_get_file, mock_requests_get):
		mock_get_file.return_value = "https://example.com/file"

		fake_response = type("Resp", (), {})()
		fake_response.status_code = 200
		fake_response.ok = True
		fake_response.close = lambda: None
		fake_response.text = ""
		fake_response.iter_content = lambda chunk_size=8192: [b"{\"hello\":\"world\"}"]
		mock_requests_get.return_value = fake_response

		stored = StoredFile.objects.create(
			file_id="file-1",
			message_id=10,
			original_filename="hello.json",
			mime_type="application/json",
			size_bytes=15,
			uploader=self.user,
			bot=self.bot,
			channel=self.channel,
			is_large_file=False,
		)

		resp = self.client.get(f"/files/download/{stored.file_id}/", **self._headers())
		self.assertEqual(resp.status_code, 200)
		self.assertEqual(b"".join(resp.streaming_content), b"{\"hello\":\"world\"}")

	def test_delete_via_api_key_works_for_owner(self):
		stored = StoredFile.objects.create(
			file_id="delete-me",
			message_id=10,
			original_filename="bye.txt",
			mime_type="text/plain",
			size_bytes=5,
			uploader=self.user,
			bot=self.bot,
			channel=self.channel,
		)

		with patch("files.views.delete_message_via_bot") as mock_delete:
			resp = self.client.delete(f"/files/delete/{stored.file_id}/", **self._headers())
		self.assertEqual(resp.status_code, 200)
		self.assertFalse(StoredFile.objects.filter(file_id="delete-me").exists())
		mock_delete.assert_not_called()
		self.assertIsNotNone(StoredFile.all_objects.get(file_id='delete-me').deleted_at)

	def test_delete_via_api_key_forbidden_for_other_user(self):
		other = User.objects.create_user(username="other@example.com", password="pass")
		stored = StoredFile.objects.create(
			file_id="delete-no",
			message_id=10,
			original_filename="no.txt",
			mime_type="text/plain",
			size_bytes=5,
			uploader=other,
			bot=self.bot,
			channel=self.channel,
		)

		resp = self.client.delete(f"/files/delete/{stored.file_id}/", **self._headers())
		self.assertEqual(resp.status_code, 404)
		self.assertTrue(StoredFile.objects.filter(file_id="delete-no").exists())


class UploadedFilesPageTests(TestCase):
	"""Tests for the uploaded_files_page view (page-level, login required)."""

	def setUp(self):
		self.user = User.objects.create_user(username="user@example.com", password="pass123")
		self.bot = Bot.objects.create(name="bot", token="123:abc", username="botuser")
		self.channel = TelegramChannel.objects.create(name="chan", chat_id="-10012345")
		self.dining_room = DiningRoom.objects.create(name="room", current_channel=self.channel)
		DiningRoomMember.objects.create(user=self.user, dining_room=self.dining_room)
		self.api_key = APIKey.objects.create(user=self.user, key="sk-aaaaaaaaaaaaabcd", name="test-key")
		self.client = Client()

	def test_uploaded_files_page_redirects_unauthenticated(self):
		"""Unauthenticated request should redirect to login."""
		resp = self.client.get("/files/uploaded/json/")
		self.assertEqual(resp.status_code, 302)
		self.assertIn("/login/", resp.url)

	def test_uploaded_files_page_returns_200_authenticated(self):
		"""Authenticated request should return 200 and render template."""
		self.client.login(username="user@example.com", password="pass123")
		resp = self.client.get("/files/uploaded/json/")
		self.assertEqual(resp.status_code, 200)
		self.assertEqual(resp["Content-Type"], "application/json")

	def test_uploaded_files_page_context_has_empty_list_when_no_files(self):
		"""When user has no files, context should have empty files list."""
		self.client.login(username="user@example.com", password="pass123")
		resp = self.client.get("/files/uploaded/json/")
		self.assertEqual(resp.status_code, 200)
		files = resp.json()["files"]
		self.assertEqual(len(files), 0)

	def test_uploaded_files_page_lists_user_files(self):
		"""Page should list files uploaded by authenticated user."""
		stored1 = StoredFile.objects.create(
			file_id="file-1",
			message_id=1,
			original_filename="test.txt",
			mime_type="text/plain",
			size_bytes=100,
			uploader=self.user,
			bot=self.bot,
			channel=self.channel,
			api_key=self.api_key,
			is_large_file=False,
		)
		stored2 = StoredFile.objects.create(
			file_id="file-2",
			message_id=2,
			original_filename="photo.jpg",
			mime_type="image/jpeg",
			size_bytes=5000,
			uploader=self.user,
			bot=self.bot,
			channel=self.channel,
			api_key=self.api_key,
			is_large_file=False,
		)

		self.client.login(username="user@example.com", password="pass123")
		resp = self.client.get("/files/uploaded/json/")
		self.assertEqual(resp.status_code, 200)
		files = resp.json()["files"]
		self.assertEqual(len(files), 2)

		file_ids = [f["file_id"] for f in files]
		self.assertIn("file-1", file_ids)
		self.assertIn("file-2", file_ids)

	def test_uploaded_files_page_file_entry_structure(self):
		"""File entries should have all expected fields."""
		stored = StoredFile.objects.create(
			file_id="file-complete",
			message_id=99,
			original_filename="document.pdf",
			mime_type="application/pdf",
			size_bytes=50000,
			uploader=self.user,
			bot=self.bot,
			channel=self.channel,
			api_key=self.api_key,
			is_large_file=False,
		)

		self.client.login(username="user@example.com", password="pass123")
		resp = self.client.get("/files/uploaded/json/")
		self.assertEqual(resp.status_code, 200)
		files = resp.json()["files"]
		self.assertEqual(len(files), 1)

		file_entry = files[0]
		self.assertEqual(file_entry["file_id"], "file-complete")
		self.assertEqual(file_entry["original_filename"], "document.pdf")
		self.assertEqual(file_entry["mime_type"], "application/pdf")
		self.assertEqual(file_entry["size_bytes"], 50000)
		self.assertEqual(file_entry["upload_method"], "bot")
		self.assertIn("view_url", file_entry)
		self.assertIn("download_url", file_entry)
		self.assertEqual(file_entry["api_key_masked"], self.api_key.masked_key())
		self.assertEqual(file_entry["api_key_name"], "test-key")

	def test_uploaded_files_page_excludes_other_user_files(self):
		"""Page should only show files owned by authenticated user."""
		other_user = User.objects.create_user(username="other@example.com", password="pass")
		other_key = APIKey.objects.create(user=other_user, key="sk-zzzzzzzzzzzz1234")

		# Create file for authenticated user
		StoredFile.objects.create(
			file_id="my-file",
			message_id=1,
			original_filename="mine.txt",
			mime_type="text/plain",
			size_bytes=100,
			uploader=self.user,
			bot=self.bot,
			channel=self.channel,
			api_key=self.api_key,
		)

		# Create file for other user
		StoredFile.objects.create(
			file_id="other-file",
			message_id=2,
			original_filename="theirs.txt",
			mime_type="text/plain",
			size_bytes=100,
			uploader=other_user,
			bot=self.bot,
			channel=self.channel,
			api_key=other_key,
		)

		self.client.login(username="user@example.com", password="pass123")
		resp = self.client.get("/files/uploaded/json/")
		self.assertEqual(resp.status_code, 200)
		files = resp.json()["files"]
		self.assertEqual(len(files), 1)
		self.assertEqual(files[0]["file_id"], "my-file")

	def test_uploaded_files_page_shows_large_file_upload_method(self):
		"""File entry should show correct upload_method for large files (user_client vs bot)."""
		# Small file (uploaded via bot)
		stored_small = StoredFile.objects.create(
			file_id="small-file",
			message_id=1,
			original_filename="small.txt",
			mime_type="text/plain",
			size_bytes=1000,
			uploader=self.user,
			bot=self.bot,
			channel=self.channel,
			is_large_file=False,
		)

		# Large file (uploaded via user_client)
		stored_large = StoredFile.objects.create(
			file_id="large-file",
			message_id=2,
			original_filename="large.iso",
			mime_type="application/octet-stream",
			size_bytes=100 * 1024 * 1024,  # 100MB
			uploader=self.user,
			bot=None,
			channel=self.channel,
			is_large_file=True,
		)

		self.client.login(username="user@example.com", password="pass123")
		resp = self.client.get("/files/uploaded/json/")
		self.assertEqual(resp.status_code, 200)
		files = resp.json()["files"]
		self.assertEqual(len(files), 2)

		# Find entries by file_id
		small_entry = next(f for f in files if f["file_id"] == "small-file")
		large_entry = next(f for f in files if f["file_id"] == "large-file")

		self.assertEqual(small_entry["upload_method"], "bot")
		self.assertEqual(large_entry["upload_method"], "user_client")

	def test_uploaded_files_page_file_without_api_key(self):
		"""File entry should handle api_key being None (mask and name)."""
		stored = StoredFile.objects.create(
			file_id="file-no-key",
			message_id=10,
			original_filename="orphan.txt",
			mime_type="text/plain",
			size_bytes=100,
			uploader=self.user,
			bot=self.bot,
			channel=self.channel,
			api_key=None,  # No API key associated
		)

		self.client.login(username="user@example.com", password="pass123")
		resp = self.client.get("/files/uploaded/json/")
		self.assertEqual(resp.status_code, 200)
		files = resp.json()["files"]
		self.assertEqual(len(files), 1)

		file_entry = files[0]
		self.assertIsNone(file_entry["api_key_masked"])
		self.assertIsNone(file_entry["api_key_name"])
