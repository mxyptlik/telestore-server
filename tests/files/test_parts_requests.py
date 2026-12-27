"""What a client is told about a split upload: receipts, refusals, cancelling, completing."""
import hashlib
import json
import os
import random
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import APIKey, PartOrphan, ResumableUpload, StoredFile, StoredFilePart
from files.parts import pipeline, views
from files.upload_slots import chunk_slots
from tests.files.parts_support import CHUNK, PART, SESSION_ROOT, SplitFixture

DATA = random.Random(31).randbytes(3 * PART + 5)
DIGEST = hashlib.sha256(DATA).hexdigest()
API_ROOT = '/files/upload/api/resumable/'


class RequestFixture(SplitFixture):
    def setUp(self):
        super().setUp()
        self.upload_id = self.create(DATA).json()['upload_id']
        self.url = SESSION_ROOT + self.upload_id + '/'
        self.pump = pipeline.schedule_pump      # the fixture's mock
        self.pump.reset_mock()

    def row(self):
        return ResumableUpload.objects.get(pk=self.upload_id)

    def change(self, **values):
        ResumableUpload.objects.filter(pk=self.upload_id).update(**values)

    def expire(self):
        self.change(expires_at=timezone.now() - timedelta(seconds=1))

    def send(self, *indexes):
        for index in indexes:
            for offset in range(index * PART, min((index + 1) * PART, len(DATA)), CHUNK):
                response = self.chunk(self.upload_id, offset, DATA[offset:offset + CHUNK])
                self.assertEqual(response.status_code, 200, response.content)

    def assert_pumped(self):
        self.pump.assert_called_once_with(self.row().pk)

    def assert_refused(self, response, status, code, message):
        """A refusal carries the whole receipt, so the client can carry on from it."""
        self.assertEqual(response.status_code, status, response.content)
        body = response.json()
        self.assertEqual((body['status'], body['code'], body['error']), ('error', code, message))
        self.assertEqual({**body, 'status': None}, {**views.payload(self.row()), 'status': None,
                                                    'code': code, 'error': message})
        self.assertEqual(response['Upload-Offset'], str(body['offset']))

    def assert_plain_error(self, response, status, message):
        self.assertEqual(response.status_code, status, response.content)
        self.assertEqual(response.json(), {'error': message, 'status': 'error'})


class ReceiptTests(RequestFixture, TestCase):
    maxDiff = None

    @override_settings(UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS=5)
    def test_receipt_of_an_upload_that_is_receiving(self):
        self.send(0)
        self.chunk(self.upload_id, PART + CHUNK, DATA[PART + CHUNK:PART + 2 * CHUNK])      # leaves a gap
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        self.assertEqual(response.json(), {
            'upload_id': self.upload_id, 'status': 'receiving', 'offset': PART, 'size_bytes': len(DATA),
            'chunk_max_bytes': CHUNK, 'expires_at': self.row().expires_at.isoformat(),
            'task_id': None, 'job_id': None, 'supports_parallel_chunks': True, 'max_parallel_chunks': 5,
            'chunk_mode': 'split', 'received_ranges': [[0, PART], [PART + CHUNK, PART + 2 * CHUNK]],
            'received_ranges_truncated': False, 'received_bytes': PART + CHUNK, 'part_size': PART,
            'part_window': 2, 'part_count': 4, 'window_end': 2 * PART, 'parts_stored': 0, 'parts_failed': 0,
        })

    @override_settings(UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS=5)
    def test_head_carries_the_same_facts_as_headers(self):
        self.send(0)
        self.chunk(self.upload_id, PART + CHUNK, DATA[PART + CHUNK:PART + 2 * CHUNK])
        response = self.client.head(self.url)
        self.assertEqual((response.status_code, response.content), (204, b''))
        expected = {
            'Upload-Offset': PART, 'Upload-Length': len(DATA), 'Upload-Status': 'receiving', 'Upload-Task-Id': '',
            'Upload-Job-Id': '', 'Upload-Chunk-Max-Bytes': CHUNK, 'Upload-Chunk-Mode': 'split',
            'Upload-Max-Parallel-Chunks': 5, 'Upload-Received-Bytes': PART + CHUNK, 'Upload-Part-Size': PART,
            'Upload-Part-Window': 2, 'Upload-Window-End': 2 * PART,
        }
        self.assertEqual({name: value for name, value in response.headers.items() if name.startswith('Upload-')},
                         {name: str(value) for name, value in expected.items()})
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        self.change(expected_sha256=DIGEST)
        self.assertEqual(self.client.head(self.url)['Upload-SHA256'], DIGEST)

    def test_a_very_long_list_of_ranges_is_cut_and_says_so(self):
        for count, truncated in ((2048, False), (2049, True)):
            self.change(expected_size_bytes=10_000, received_ranges=[[4 * i, 4 * i + 1] for i in range(count)])
            body = self.receipt(self.upload_id)
            self.assertEqual((len(body['received_ranges']), body['received_ranges_truncated']), (2048, truncated))
            self.assertEqual(body['received_bytes'], count)

    def test_receipt_counts_stored_and_parked_parts_and_names_the_error(self):
        parts = StoredFilePart.objects.filter(upload_id=self.upload_id)
        parts.filter(index=0).update(state='stored', channel=self.channel, message_id=5)
        parts.filter(index__in=(1, 2)).update(state='staged', attempts=1000)
        self.change(status='failed', error_code='checksum_mismatch', expected_sha256=DIGEST)
        body = self.receipt(self.upload_id)
        self.assertEqual((body['parts_stored'], body['parts_failed']), (1, 2))
        self.assertEqual((body['error_code'], body['sha256']), ('checksum_mismatch', DIGEST))
        self.assertEqual(body['window_end'], len(DATA))      # nothing is refused by the window any more
        self.assertNotIn('file_id', body)

    def test_receipt_of_a_finished_upload_describes_the_file(self):
        upload_id = self.upload_all(DATA)
        self.assertEqual(self.drive(upload_id), 'completed')
        stored = StoredFile.objects.get()
        body = self.receipt(upload_id)
        described = {key: body[key] for key in ('file_id', 'filename', 'mime_type', 'stored_size_bytes', 'sha256')}
        self.assertEqual(described, {'file_id': stored.file_id, 'filename': 'big.bin', 'sha256': DIGEST,
                                     'mime_type': 'application/octet-stream', 'stored_size_bytes': len(DATA)})
        StoredFile.objects.update(display_name='Renamed.bin', content_sha256='')
        body = self.receipt(upload_id)
        self.assertEqual((body['filename'], body['sha256']), ('Renamed.bin', DIGEST))   # digest from the receipt
        ResumableUpload.objects.filter(pk=upload_id).update(expected_sha256='')
        self.assertEqual(self.receipt(upload_id)['sha256'], '')

    def test_reading_a_receipt_past_its_time_expires_it(self):
        old = timezone.now() - timedelta(days=1)
        self.change(expires_at=timezone.now() - timedelta(seconds=1), updated_at=old)
        self.assertEqual(self.receipt(self.upload_id)['status'], 'expired')
        self.assertEqual(self.row().status, 'expired')
        self.assertGreater(self.row().updated_at, old)
        self.assert_pumped()                                  # so its parts are cleaned up
        self.pump.reset_mock()
        self.assertEqual(self.receipt(self.upload_id)['status'], 'expired')
        self.pump.assert_not_called()

    def test_only_a_receiving_upload_expires(self):
        self.change(status='finalizing', expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.receipt(self.upload_id)['status'], 'finalizing')
        self.pump.assert_not_called()


class ChunkRequestTests(RequestFixture, TestCase):
    def test_a_chunk_for_an_expired_upload_is_gone(self):
        self.expire()
        self.assert_plain_error(self.chunk(self.upload_id, 0, DATA[:CHUNK]), 410, 'Upload receipt has expired')

    def test_a_chunk_after_the_upload_was_accepted_is_a_conflict(self):
        for status in ('finalizing', 'completed', 'failed'):
            self.change(status=status)
            self.assert_refused(self.chunk(self.upload_id, 0, DATA[:CHUNK]), 409, 'not_receiving',
                                'This upload is no longer receiving chunks')

    def test_a_chunk_needs_a_numeric_offset(self):
        message = 'Upload-Offset header is required'
        kind = {'content_type': 'application/offset+octet-stream'}
        self.assert_plain_error(self.client.patch(self.url, data=DATA[:CHUNK], **kind), 400, message)
        self.assert_plain_error(self.chunk(self.upload_id, 'first', DATA[:CHUNK]), 400, message)

    def test_empty_and_oversized_chunks_are_refused(self):
        message = 'Invalid or oversized upload chunk'
        self.assert_plain_error(self.chunk(self.upload_id, 0, b''), 400, message)
        self.assert_plain_error(self.chunk(self.upload_id, 0, DATA[:CHUNK + 1]), 400, message)
        self.assertEqual(self.row().received_ranges, [])
        self.assertEqual(self.chunk(self.upload_id, 0, DATA[:CHUNK]).status_code, 200)

    @override_settings(UPLOAD_USER_MAX_PARALLEL_CHUNKS=1)
    def test_a_chunk_waits_while_the_account_sends_too_many(self):
        with chunk_slots.hold(self.user.pk, 1) as admitted:
            self.assertTrue(admitted)
            response = self.chunk(self.upload_id, 0, DATA[:CHUNK])
        self.assertEqual((response.status_code, response.json()['code']), (429, 'too_many_user_chunks'))
        self.assertEqual(self.chunk(self.upload_id, 0, DATA[:CHUNK]).status_code, 200)

    def test_api_clients_must_name_the_chunk_content_type(self):
        raw = APIKey.generate_key()
        key = APIKey.objects.create(user=self.user, key=raw)
        self.change(api_key=key, request_key=uuid4())
        self.client.logout()
        send = {'data': DATA[:CHUNK], 'HTTP_UPLOAD_OFFSET': '0', 'HTTP_X_API_KEY': raw}
        url = API_ROOT + self.upload_id + '/'
        self.assert_plain_error(self.client.patch(url, content_type='application/octet-stream', **send), 415,
                                'Upload chunks must use application/offset+octet-stream.')
        self.assertEqual(self.client.patch(url, content_type='application/offset+octet-stream', **send).status_code,
                         200)

    @pytest.mark.invariant('INV-PRT-006')
    def test_the_window_refuses_only_new_bytes_past_its_end(self):
        beyond = self.chunk(self.upload_id, 2 * PART - CHUNK + 1, DATA[2 * PART - CHUNK + 1:2 * PART + 1])
        self.assert_refused(beyond, 429, 'part_window_full',
                            'The server is still storing earlier parts; retry this chunk shortly.')
        self.assertEqual(beyond['Retry-After'], '2')
        self.assertEqual(os.listdir(self.row().receipt_path), [])
        end = self.chunk(self.upload_id, 3 * PART, DATA[3 * PART:])        # up to the last byte of the file
        self.assertEqual((end.status_code, end.json()['code']), (429, 'part_window_full'))
        last = self.chunk(self.upload_id, 2 * PART - CHUNK, DATA[2 * PART - CHUNK:2 * PART])
        self.assertEqual(last.status_code, 200)               # ends exactly at the window's end
        self.change(received_ranges=[[0, 3 * PART]])
        repeated = self.chunk(self.upload_id, 2 * PART, DATA[2 * PART:2 * PART + CHUNK])
        self.assertEqual((repeated.status_code, repeated.json()['chunk']), (200, 'duplicate'))

    def test_a_chunk_outside_the_file_is_not_a_window_problem(self):
        self.assertEqual(self.chunk(self.upload_id, -1, DATA[:CHUNK]).status_code, 400)
        self.assertEqual(self.chunk(self.upload_id, len(DATA) - 1, DATA[:CHUNK]).status_code, 413)

    @override_settings(UPLOAD_RESUMABLE_TTL_SECONDS=5000)
    def test_every_accepted_chunk_keeps_the_upload_alive(self):
        self.change(expires_at=timezone.now() + timedelta(seconds=5))
        self.chunk(self.upload_id, 0, DATA[:CHUNK])
        left = (self.row().expires_at - timezone.now()).total_seconds()
        self.assertTrue(4900 < left <= 5000, left)
        self.change(expires_at=timezone.now() + timedelta(seconds=5))
        self.chunk(self.upload_id, 4 * PART, DATA[:CHUNK])        # refused: no extension
        self.assertLess((self.row().expires_at - timezone.now()).total_seconds(), 6)

    def test_the_pump_is_woken_when_a_part_becomes_complete(self):
        pieces = list(range(0, PART, CHUNK))
        for offset in pieces[1:]:
            self.chunk(self.upload_id, offset, DATA[offset:offset + CHUNK])
        self.pump.assert_not_called()
        self.chunk(self.upload_id, 0, DATA[:CHUNK])               # the piece that was missing
        self.assert_pumped()
        self.pump.reset_mock()
        StoredFilePart.objects.filter(upload_id=self.upload_id, index=0).update(state='staged')
        self.chunk(self.upload_id, PART, DATA[PART:PART + CHUNK])
        self.pump.assert_not_called()                              # part 0 is already taken care of

    def test_a_chunk_across_two_parts_wakes_the_pump_for_the_first(self):
        self.change(received_ranges=[[0, PART - 8]], received_size_bytes=PART - 8)
        self.assertEqual(self.chunk(self.upload_id, PART - 8, DATA[PART - 8:PART + 8]).status_code, 200)
        self.assert_pumped()


class CancelTests(RequestFixture, TestCase):
    """DELETE on a split receipt: the client gives the upload up."""

    @pytest.mark.invariant('INV-PRT-004')
    def test_cancelling_frees_the_disk_and_removes_the_sent_parts(self):
        self.send(0, 1)
        self.drive(self.upload_id)
        self.send(2)
        folder = self.row().receipt_path
        self.assertEqual(len(self.telegram.message_ids()), 2)
        self.assertTrue(os.listdir(folder))
        self.pump.reset_mock()
        response = self.client.delete(self.url)
        self.assertEqual((response.status_code, response.content), (204, b''))
        self.assertEqual(self.row().status, 'expired')
        self.assert_pumped()
        self.assertEqual(self.drive(self.upload_id), 'expired')       # what the woken worker does
        self.assertFalse(os.path.exists(folder))
        self.assertEqual(self.row().receipt_path, '')
        self.assertEqual(set(PartOrphan.objects.values_list('reason', flat=True)), {'abandoned_upload'})
        self.assertEqual(pipeline.delete_orphans(self.telegram), {'deleted': 2})
        self.assertEqual(self.telegram.message_ids(), [])
        self.assertFalse(StoredFile.objects.exists())
        self.assert_plain_error(self.chunk(self.upload_id, 0, DATA[:CHUNK]), 410, 'Upload receipt has expired')

    @pytest.mark.invariant('INV-PRT-004')
    def test_a_part_still_being_sent_when_the_upload_is_cancelled_is_removed_too(self):
        self.send(0)
        pipeline.pump(self.upload_id, self.telegram, dispatch=False)
        part = StoredFilePart.objects.get(upload_id=self.upload_id, index=0)
        claim = pipeline.claim_part(part.pk)
        sent = pipeline.send_part(claim, self.telegram)
        self.assertEqual(self.client.delete(self.url).status_code, 204)
        pipeline.pump(self.upload_id, self.telegram, dispatch=False)
        self.assertNotEqual(self.row().receipt_path, '')              # the worker may still read the bytes
        self.assertTrue(pipeline.commit_part(claim, sent))
        self.assertEqual(self.drive(self.upload_id), 'expired')
        self.assertEqual(self.row().receipt_path, '')
        self.assertEqual(pipeline.delete_orphans(self.telegram), {'deleted': 1})
        self.assertEqual(self.telegram.message_ids(), [])

    def test_cancelling_closes_the_receipt_for_chunks_in_flight(self):
        before = self.row()
        old = timezone.now() - timedelta(days=1)
        self.change(inflight_ranges=[{'token': 'x', 'start': 0, 'end': 5}], range_version=7, updated_at=old)
        self.client.delete(self.url)
        after = self.row()
        self.assertEqual((after.inflight_ranges, after.range_version), ([], 8))
        self.assertLess(after.expires_at, before.expires_at)
        self.assertLessEqual(after.expires_at, timezone.now())
        self.assertGreater(after.updated_at, old)

    def test_cancelling_again_or_after_a_failure_is_harmless(self):
        for status in ('expired', 'failed'):
            self.pump.reset_mock()
            self.change(status=status, range_version=3)
            self.assertEqual(self.client.delete(self.url).status_code, 204)
            self.assertEqual((self.row().status, self.row().range_version), (status, 3))
            self.assert_pumped()

    def test_an_accepted_upload_cannot_be_cancelled(self):
        for status in ('finalizing', 'completed'):
            self.change(status=status)
            self.assert_refused(self.client.delete(self.url), 409, 'not_receiving',
                                'This upload was already accepted and cannot be discarded.')
            self.assertEqual(self.row().status, status)
        self.pump.assert_not_called()

    def test_another_account_cannot_cancel(self):
        from core.models import User
        self.client.force_login(User.objects.create_user(username='split-stranger'))
        self.assertEqual(self.client.delete(self.url).status_code, 404)
        self.assertEqual(self.row().status, 'receiving')


class CompleteTests(RequestFixture, TestCase):
    def finish(self, digest=''):
        return views.complete(ResumableUpload.objects.all(), self.upload_id, digest)

    def assert_reply(self, response, status, message):
        self.assertEqual((response.status_code, json.loads(response.content)),
                         (status, {'error': message, 'status': 'error'}))

    def test_an_unknown_upload_is_not_found(self):
        response = views.complete(ResumableUpload.objects.none(), self.upload_id)
        self.assert_reply(response, 404, 'Upload receipt not found')

    def test_an_expired_upload_cannot_be_completed(self):
        self.change(received_ranges=[[0, len(DATA)]])
        self.expire()
        self.assert_reply(self.finish(), 410, 'Upload receipt has expired')
        self.change(status='expired', expires_at=timezone.now() + timedelta(days=1))
        self.assert_reply(self.finish(), 410, 'Upload receipt has expired')
        self.assertEqual(self.row().status, 'expired')

    def assert_conflict(self, code, message):
        response = self.finish()
        body = json.loads(response.content)
        self.assertEqual((response.status_code, body['code'], body['error']), (409, code, message))

    def test_a_failed_upload_says_why(self):
        message = 'This upload failed verification. Upload the file again.'
        self.change(status='failed', error_code='checksum_mismatch')
        self.assert_conflict('checksum_mismatch', message)
        self.change(error_code='')
        self.assert_conflict('upload_failed', message)
        self.pump.assert_not_called()

    def test_missing_bytes_keep_the_upload_open(self):
        self.change(received_ranges=[[0, len(DATA) - 1]])
        self.assert_conflict('incomplete', 'Upload is incomplete or expired')
        self.assertEqual(self.row().status, 'receiving')
        self.pump.assert_not_called()

    def test_completing_is_accepted_once_and_repeating_it_is_safe(self):
        self.change(received_ranges=[[0, len(DATA)]], range_version=4,
                    inflight_ranges=[{'token': 'x', 'start': 0, 'end': 5}])
        for _ in range(2):
            self.pump.reset_mock()
            response = self.finish(DIGEST)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(json.loads(response.content), views.payload(self.row()))
            row = self.row()
            self.assertEqual((row.status, row.expected_sha256, row.range_version, row.inflight_ranges),
                             ('finalizing', DIGEST, 5, []))
            self.assert_pumped()

    def test_a_digest_given_at_the_start_is_not_replaced(self):
        self.change(received_ranges=[[0, len(DATA)]], expected_sha256='a' * 64)
        with patch.object(pipeline, 'request_finalize', wraps=pipeline.request_finalize) as finalize:
            self.assertEqual(self.finish(DIGEST).status_code, 202)
        finalize.assert_called_once_with(self.row().pk, '')
        self.assertEqual(self.row().expected_sha256, 'a' * 64)
        self.assertFalse(pipeline.request_finalize(self.upload_id, DIGEST))       # no longer receiving
        self.assertEqual(self.row().expected_sha256, 'a' * 64)


class AdmissionTests(SplitFixture, TestCase):
    def ask(self, **changes):
        return views.split_requested({'parallel': True, 'split': True, **changes}, self.user, 10)

    def test_split_is_used_only_when_asked_for_and_allowed(self):
        self.assertTrue(self.ask())
        for refused in ({'parallel': False}, {'parallel': 1}, {'parallel': None}, {'split': False}, {'split': 1}):
            self.assertFalse(self.ask(**refused), refused)
        self.assertFalse(views.split_requested(None, self.user, 10))
        self.assertFalse(views.split_requested(['parallel'], self.user, 10))
        with override_settings(UPLOAD_RESUMABLE_PARALLEL_ENABLED=False):
            self.assertFalse(self.ask())
        with override_settings(FEATURE_FLAGS={'split_uploads': False}):
            self.assertFalse(self.ask())

    def test_a_file_larger_than_one_message_is_always_split(self):
        with patch('core.staging.upload_file_limit', return_value=100):
            self.assertFalse(views.split_requested({'parallel': True}, self.user, 100))
            self.assertTrue(views.split_requested({'parallel': True}, self.user, 101))

    def test_impossible_sizes_are_refused_with_the_limit(self):
        with override_settings(UPLOAD_MAX_FILE_BYTES=5000):
            for size in (0, -1):
                response = views.size_rejection(self.user, size)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(json.loads(response.content), {
                    'status': 'error', 'code': 'file_empty', 'error': 'Choose a file with at least one byte.'})
            response = views.size_rejection(self.user, 5001)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(json.loads(response.content), {
                'status': 'error', 'code': 'file_size_limit', 'max_file_bytes': 5000,
                'error': 'This deployment allows uploads of up to 5,000 bytes.'})
            self.assertIsNone(views.size_rejection(self.user, 1))
            self.assertIsNone(views.size_rejection(self.user, 5000))

    def test_the_rollout_list_names_accounts(self):
        from files.parts import config
        with override_settings(UPLOAD_SPLIT_USERS=' someone , split-owner ,'):
            self.assertTrue(config.split_enabled_for(self.user))
            self.assertFalse(config.split_enabled_for(None))
            self.assertFalse(config.split_enabled_for(AnonymousUser()))
        with override_settings(UPLOAD_SPLIT_USERS='SuperUsers'):
            self.assertFalse(config.split_enabled_for(self.user))
            self.user.is_superuser = True
            self.assertTrue(config.split_enabled_for(self.user))
        for empty in ('', '  ', None):
            with override_settings(UPLOAD_SPLIT_USERS=empty):
                self.assertTrue(config.split_enabled_for(None))

    def test_without_the_fast_hash_split_needs_an_explicit_setting(self):
        from files.parts import config
        with patch('files.parts.hashing.fast_backend_available', return_value=False):
            self.assertTrue(config.split_enabled_for(self.user))      # the fixture allows the slow hash
            with override_settings(UPLOAD_SPLIT_ALLOW_SLOW_HASH=False):
                self.assertFalse(config.split_enabled_for(self.user))
        with override_settings(UPLOAD_SPLIT_ALLOW_SLOW_HASH=False), \
                patch('files.parts.hashing.fast_backend_available', return_value=True):
            self.assertTrue(config.split_enabled_for(self.user))

    def test_retry_delays_double_up_to_the_limit(self):
        from files.parts import config
        with override_settings(UPLOAD_PART_RETRY_MAX_SECONDS=60):
            self.assertEqual([config.retry_delay(n) for n in (0, 1, 2, 3, 4, 5, 9)], [5, 5, 10, 20, 40, 60, 60])
