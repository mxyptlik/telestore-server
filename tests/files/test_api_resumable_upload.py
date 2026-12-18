import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core.models import APIKey, DiningRoom, DiningRoomMember, ResumableUpload, StagedObject, TelegramChannel, UploadJob, User


API_ROOT = '/files/upload/api/resumable/'
FILE = b'abcdefgh'


class ResumableAPIFixture:
    def setUp(self):
        super().setUp()
        self.incoming = TemporaryDirectory()
        self.staging = TemporaryDirectory()
        self.addCleanup(self.incoming.cleanup)
        self.addCleanup(self.staging.cleanup)
        config = self.settings(UPLOAD_RESUMABLE_DIR=self.incoming.name, UPLOAD_STAGING_DIR=self.staging.name,
                               UPLOAD_RESUMABLE_CHUNK_MAX_BYTES=4, UPLOAD_DISK_MIN_FREE_BYTES=1)
        config.enable()
        self.addCleanup(config.disable)
        publisher = patch('files.views.publish_outbox_entry', return_value=None)
        self.publish = publisher.start()
        self.addCleanup(publisher.stop)
        self.user = User.objects.create_user(username='resumable-api-owner')
        self.other = User.objects.create_user(username='resumable-api-other')
        channel = TelegramChannel.objects.create(name='api receipts', chat_id='-1006789')
        room = DiningRoom.objects.create(name='api receipts', current_channel=channel)
        DiningRoomMember.objects.create(user=self.user, dining_room=room)
        DiningRoomMember.objects.create(user=self.other, dining_room=room)
        self.raw = APIKey.generate_key()
        self.key = APIKey.objects.create(user=self.user, key=self.raw)
        self.other_key = APIKey.generate_key()
        APIKey.objects.create(user=self.other, key=self.other_key)
        self.same_user_key = APIKey.generate_key()
        APIKey.objects.create(user=self.user, key=self.same_user_key)
        self.request_key = str(uuid4())

    @staticmethod
    def payload(data=FILE, **overrides):
        return {'filename': 'data.bin', 'size_bytes': len(data), 'mime_type': 'application/octet-stream',
                'sha256': hashlib.sha256(data).hexdigest(), **overrides}

    def create(self, *, client=None, key=None, request_key=None, data=FILE, **overrides):
        return (client or self.client).post(API_ROOT, json.dumps(self.payload(data, **overrides)),
            content_type='application/json', HTTP_X_API_KEY=key or self.raw,
            HTTP_IDEMPOTENCY_KEY=request_key or self.request_key)

    def chunk(self, identifier, offset, data, *, client=None, key=None):
        return (client or self.client).patch(API_ROOT + identifier + '/', data=data,
            content_type='application/offset+octet-stream', HTTP_UPLOAD_OFFSET=str(offset),
            HTTP_X_API_KEY=key or self.raw)

    def complete(self, identifier, *, client=None, key=None):
        return (client or self.client).post(API_ROOT + identifier + '/complete/', HTTP_X_API_KEY=key or self.raw)

    def head(self, identifier, *, key=None):
        return self.client.head(API_ROOT + identifier + '/', HTTP_X_API_KEY=key or self.raw)

    def fill(self, identifier, data=FILE):
        for offset in range(0, len(data), 4):
            self.assertEqual(self.chunk(identifier, offset, data[offset:offset+4]).status_code, 200)


class APIResumableUploadTests(ResumableAPIFixture, TestCase):
    def test_api_key_is_required_and_valid_api_requests_do_not_need_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(API_ROOT, json.dumps(self.payload()), content_type='application/json').status_code, 401)
        response = self.create(client=client)
        self.assertEqual(response.status_code, 201)
        identifier = response.json()['upload_id']
        self.assertEqual(self.chunk(identifier, 0, FILE[:4], client=client).status_code, 200)
        self.assertEqual(self.complete(identifier, client=client).status_code, 409)

    def test_create_requires_valid_uuid_body_digest_filename_integer_and_size(self):
        malformed = [{'sha256': 'not-a-digest'}, {'sha256': None}, {'filename': '../file'},
                     {'filename': '.'}, {'filename': 'x' * 256}, {'size_bytes': 1.5},
                     {'size_bytes': True}, {'size_bytes': 0}, {'size_bytes': -1}]
        for overrides in malformed:
            with self.subTest(overrides=overrides):
                self.assertEqual(self.create(**overrides).status_code, 400)
        self.assertEqual(self.create(request_key='invalid').status_code, 400)
        with self.settings(UPLOAD_MAX_FILE_BYTES=4):
            self.assertEqual(self.create(size_bytes=5).status_code, 400)
            self.assertEqual(self.create(data=b'abcd').status_code, 201)
        self.assertEqual(ResumableUpload.objects.count(), 1)

    def test_receipt_replay_is_content_and_key_bound_but_uuid_is_scoped_to_user(self):
        first = self.create()
        self.assertEqual(first.status_code, 201)
        replay = self.create()
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(first.json()['upload_id'], replay.json()['upload_id'])
        for kwargs in ({'data': b'ijklmnop'}, {'filename': 'other.bin'}, {'data': b'abcd'}, {'key': self.same_user_key}):
            with self.subTest(kwargs=kwargs):
                conflict = self.create(**kwargs)
                self.assertEqual(conflict.status_code, 409)
                self.assertEqual(conflict.json()['code'], 'idempotency_conflict')
        second = self.create(key=self.other_key)
        self.assertEqual(second.status_code, 201)
        self.assertNotEqual(second.json()['upload_id'], first.json()['upload_id'])
        self.assertEqual(len(list(Path(self.incoming.name).iterdir())), 2)

    def test_other_keys_and_browser_sessions_cannot_access_api_receipt(self):
        identifier = self.create().json()['upload_id']
        for other_key in (self.other_key, self.same_user_key):
            self.assertEqual(self.head(identifier, key=other_key).status_code, 404)
            self.assertEqual(self.chunk(identifier, 0, FILE[:4], key=other_key).status_code, 404)
            self.assertEqual(self.complete(identifier, key=other_key).status_code, 404)
        self.client.force_login(self.user)
        browser = f'/files/upload/resumable/{identifier}/'
        self.assertEqual(self.client.head(browser).status_code, 404)
        self.assertEqual(self.client.patch(browser, data=FILE[:4], content_type='application/offset+octet-stream',
                                            HTTP_UPLOAD_OFFSET='0').status_code, 404)
        self.assertEqual(self.client.post(browser + 'complete/').status_code, 404)
        browser_receipt = self.client.post('/files/upload/resumable/', json.dumps(self.payload()), content_type='application/json')
        self.assertEqual(browser_receipt.status_code, 201)
        self.assertEqual(self.head(browser_receipt.json()['upload_id']).status_code, 404)

    def test_chunks_resume_and_complete_once_with_api_job_identity(self):
        identifier = self.create().json()['upload_id']
        initial = self.head(identifier)
        self.assertEqual(initial['Upload-SHA256'], hashlib.sha256(FILE).hexdigest())
        self.assertEqual(initial['Upload-Offset'], '0')
        self.assertEqual(self.chunk(identifier, 0, FILE[:4]).status_code, 200)
        duplicate = self.chunk(identifier, 0, FILE[:4])
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate['Upload-Offset'], '4')
        incomplete = self.complete(identifier)
        self.assertEqual(incomplete.status_code, 409)
        self.assertEqual(incomplete.json()['offset'], 4)
        self.assertEqual(self.chunk(identifier, 4, FILE[4:]).status_code, 200)
        accepted = self.complete(identifier)
        self.assertEqual(accepted.status_code, 202)
        job = UploadJob.objects.get()
        self.assertEqual(job.api_key_id, self.key.pk)
        self.assertEqual(job.idempotency_key, f'api:{self.request_key}')
        self.assertEqual(job.verification_evidence['server_sha256'], hashlib.sha256(FILE).hexdigest())
        self.assertEqual(Path(job.staged_path).read_bytes(), FILE)
        self.assertEqual(self.head(identifier)['Upload-Task-Id'], job.task_id)
        self.assertEqual(self.head(identifier)['Upload-Offset'], str(len(FILE)))
        self.assertEqual(self.complete(identifier).json()['job_id'], job.id)
        self.assertEqual(self.create().json()['task_id'], job.task_id)
        self.assertEqual(self.chunk(identifier, 0, FILE[:4]).json()['status'], 'completed')
        status = self.client.get(f'/files/upload/requests/{self.request_key}/', HTTP_X_API_KEY=self.raw)
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()['task_id'], job.task_id)
        self.assertEqual(list(Path(self.incoming.name).iterdir()), [])
        self.assertEqual(UploadJob.objects.count(), 1)
        self.publish.assert_called_once()

    def test_bad_checksum_never_accepts_and_resets_the_same_receipt(self):
        identifier = self.create().json()['upload_id']
        self.fill(identifier, b'badbytes')
        response = self.complete(identifier)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['code'], 'checksum_mismatch')
        self.assertEqual(response.json()['offset'], 0)
        receipt = ResumableUpload.objects.get(pk=identifier)
        self.assertEqual(receipt.status, ResumableUpload.STATUS_RECEIVING)
        self.assertEqual(Path(receipt.receipt_path).read_bytes(), b'')
        self.assertFalse(UploadJob.objects.exists())
        self.assertFalse(StagedObject.objects.exists())
        self.assertEqual(list(Path(self.staging.name).iterdir()), [])
        self.publish.assert_not_called()
        self.fill(identifier)
        self.assertEqual(self.complete(identifier).status_code, 202)
        self.assertEqual(Path(UploadJob.objects.get().staged_path).read_bytes(), FILE)

    def test_disk_pressure_leaves_resumable_receipt_for_retry(self):
        identifier = self.create().json()['upload_id']
        with self.settings(UPLOAD_DISK_MIN_FREE_BYTES=2**60):
            self.assertEqual(self.chunk(identifier, 0, FILE[:4]).status_code, 507)
        self.assertEqual(self.head(identifier)['Upload-Offset'], '0')
        self.fill(identifier)
        with self.settings(UPLOAD_DISK_MIN_FREE_BYTES=2**60):
            self.assertEqual(self.complete(identifier).status_code, 507)
        receipt = ResumableUpload.objects.get(pk=identifier)
        self.assertEqual(receipt.status, ResumableUpload.STATUS_RECEIVING)
        self.assertEqual(Path(receipt.receipt_path).read_bytes(), FILE)
        self.assertFalse(UploadJob.objects.exists())
        self.assertEqual(self.complete(identifier).status_code, 202)

    def test_expired_receipt_does_not_allocate_a_new_receipt_for_same_request(self):
        identifier = self.create().json()['upload_id']
        ResumableUpload.objects.filter(pk=identifier).update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.create().status_code, 410)
        self.assertEqual(self.head(identifier).status_code, 410)
        self.assertEqual(self.complete(identifier).status_code, 410)
        self.assertEqual(ResumableUpload.objects.count(), 1)

    def test_deleted_accepted_job_cannot_reopen_the_original_receipt(self):
        identifier = self.create().json()['upload_id']
        self.fill(identifier)
        ResumableUpload.objects.filter(pk=identifier).update(status=ResumableUpload.STATUS_COMPLETED)
        self.assertEqual(self.create().status_code, 410)
        self.assertEqual(self.head(identifier).status_code, 410)
        self.assertEqual(self.complete(identifier).status_code, 410)
        self.assertFalse(UploadJob.objects.exists())
        self.publish.assert_not_called()

    def test_api_chunks_require_the_binary_protocol_content_type(self):
        identifier = self.create().json()['upload_id']
        response = self.client.patch(API_ROOT + identifier + '/', data=FILE[:4], content_type='text/plain',
                                     HTTP_UPLOAD_OFFSET='0', HTTP_X_API_KEY=self.raw)
        self.assertEqual(response.status_code, 415)
        self.assertEqual(self.head(identifier)['Upload-Offset'], '0')

    def test_revocation_denies_api_and_does_not_turn_receipt_into_browser_receipt(self):
        identifier = self.create().json()['upload_id']
        self.key.delete()
        self.assertEqual(self.head(identifier).status_code, 401)
        self.assertEqual(self.create(key=self.same_user_key).status_code, 409)
        self.client.force_login(self.user)
        self.assertEqual(self.client.head(f'/files/upload/resumable/{identifier}/').status_code, 404)

    def test_api_feature_gate_covers_every_route_independently_of_browser(self):
        identifier = self.create().json()['upload_id']
        with self.settings(FEATURE_FLAGS={'api_uploads': False}):
            self.assertEqual(self.create().status_code, 403)
            self.assertEqual(self.head(identifier).status_code, 403)
            self.assertEqual(self.chunk(identifier, 0, FILE[:4]).status_code, 403)
            self.assertEqual(self.complete(identifier).status_code, 403)
        with self.settings(FEATURE_FLAGS={'dashboard_uploads': False}):
            self.assertEqual(self.head(identifier).status_code, 204)
            self.assertEqual(self.chunk(identifier, 0, FILE[:4]).status_code, 200)

    def test_multipart_can_complete_a_matching_reserved_request_but_cannot_overwrite_digest(self):
        identifier = self.create().json()['upload_id']
        headers = {'HTTP_X_API_KEY': self.raw, 'HTTP_IDEMPOTENCY_KEY': self.request_key}
        wrong = self.client.post('/files/upload/', {'file': SimpleUploadedFile('data.bin', b'badbytes')}, **headers)
        self.assertEqual(wrong.status_code, 409)
        self.assertFalse(UploadJob.objects.exists())
        self.assertEqual(list(Path(self.staging.name).iterdir()), [])
        correct = self.client.post('/files/upload/', {'file': SimpleUploadedFile('data.bin', FILE)}, **headers)
        self.assertEqual(correct.status_code, 202)
        head = self.head(identifier)
        self.assertEqual(head['Upload-Status'], 'completed')
        self.assertEqual(head['Upload-Offset'], str(len(FILE)))
        self.assertEqual(head['Upload-Job-Id'], str(UploadJob.objects.get().pk))
        self.assertEqual(self.complete(identifier).json()['task_id'], correct.json()['task_id'])
        self.publish.assert_called_once()

    def test_existing_multipart_job_is_recovered_without_allocating_receipt_bytes(self):
        response = self.client.post('/files/upload/', {'file': SimpleUploadedFile('data.bin', FILE)},
            HTTP_X_API_KEY=self.raw, HTTP_IDEMPOTENCY_KEY=self.request_key)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.create(data=b'badbytes').status_code, 409)
        self.assertFalse(ResumableUpload.objects.exists())
        recovered = self.create()
        self.assertEqual(recovered.status_code, 200)
        self.assertEqual(recovered.json()['status'], 'completed')
        self.assertEqual(recovered.json()['task_id'], response.json()['task_id'])
        self.assertEqual(recovered.json()['offset'], len(FILE))
        self.assertEqual(list(Path(self.incoming.name).iterdir()), [])
        self.assertEqual(UploadJob.objects.count(), 1)
        self.publish.assert_called_once()


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL row locks')
class APIResumablePostgresRaces(ResumableAPIFixture, TransactionTestCase):
    def test_concurrent_create_and_chunk_replay_reserve_one_receipt_and_one_position(self):
        barrier = Barrier(2)

        def create():
            connections.close_all()
            try:
                barrier.wait(timeout=10)
                response = self.create(client=Client())
                return response.status_code, response.json()['upload_id']
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: create(), range(2)))
        self.assertEqual(sorted(status for status, _ in results), [200, 201])
        identifier = results[0][1]
        self.assertEqual(results[1][1], identifier)
        self.assertEqual(ResumableUpload.objects.count(), 1)
        self.assertEqual(len(list(Path(self.incoming.name).iterdir())), 1)

        barrier = Barrier(2)

        def patch_offset():
            connections.close_all()
            try:
                barrier.wait(timeout=10)
                return self.chunk(identifier, 0, FILE[:4], client=Client()).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _: patch_offset(), range(2)))
        self.assertEqual(sorted(statuses), [200, 409])
        self.assertEqual(ResumableUpload.objects.get().received_size_bytes, 4)

    def test_concurrent_completion_accepts_exactly_one_api_job(self):
        identifier = self.create().json()['upload_id']
        self.fill(identifier)
        barrier = Barrier(2)

        def complete():
            connections.close_all()
            try:
                barrier.wait(timeout=10)
                return self.complete(identifier, client=Client()).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _: complete(), range(2)))
        self.assertEqual(statuses, [202, 202])
        self.assertEqual(UploadJob.objects.count(), 1)
        self.assertEqual(ResumableUpload.objects.get().upload_job_id, UploadJob.objects.get().pk)
        from core.tasks import cleanup_expired_resumable_uploads
        cleanup_expired_resumable_uploads()
        self.assertEqual(list(Path(self.incoming.name).iterdir()), [])
        self.assertEqual(ResumableUpload.objects.get().receipt_path, '')
        self.assertEqual(len(list(Path(self.staging.name).iterdir())), 1)
        self.publish.assert_called_once()

    def test_concurrent_conflicting_multipart_and_receipt_cannot_both_claim_same_key(self):
        barrier = Barrier(2)

        def submit(kind):
            connections.close_all()
            try:
                client = Client()
                barrier.wait(timeout=10)
                if kind == 'receipt':
                    return self.create(client=client).status_code
                return client.post('/files/upload/', {'file': SimpleUploadedFile('data.bin', b'badbytes')},
                    HTTP_X_API_KEY=self.raw, HTTP_IDEMPOTENCY_KEY=self.request_key).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(submit, ('receipt', 'multipart')))
        self.assertIn(sorted(statuses), ([201, 409], [202, 409]))
        self.assertEqual(ResumableUpload.objects.count() + UploadJob.objects.count(), 1)
