"""Parallel, out-of-order resumable chunks (Stage 1) and the unchanged legacy protocol."""
import hashlib
import json
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.db import OperationalError, connection, connections
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from core.models import ResumableUpload, StagedObject, UploadJob
from files import parallel_chunks
from tests.files.test_api_resumable_upload import API_ROOT, ResumableAPIFixture

SESSION_ROOT = '/files/upload/resumable/'
DATA = b'0123456789'


def staged_bytes(job):
    with open(job.staged_path, 'rb') as handle:
        return handle.read()


class ParallelFixture(ResumableAPIFixture):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def session_create(self, data=DATA, *, parallel=True, client=None, **extra):
        body = {'filename': 'movie.bin', 'size_bytes': len(data), 'mime_type': 'application/octet-stream', **extra}
        if parallel is not None:
            body['parallel'] = parallel
        return (client or self.client).post(SESSION_ROOT, json.dumps(body), content_type='application/json')

    def session_chunk(self, identifier, offset, data, *, client=None):
        return (client or self.client).patch(SESSION_ROOT + identifier + '/', data=data,
            content_type='application/offset+octet-stream', HTTP_UPLOAD_OFFSET=str(offset))

    def session_complete(self, identifier, digest=None, *, client=None):
        if digest is None:
            return (client or self.client).post(SESSION_ROOT + identifier + '/complete/')
        return (client or self.client).post(SESSION_ROOT + identifier + '/complete/',
                                            json.dumps({'sha256': digest}), content_type='application/json')


class ParallelReceiptNegotiationTests(ParallelFixture, TestCase):
    def test_receipts_advertise_capability_and_only_opt_in_receipts_are_parallel(self):
        legacy = self.session_create(parallel=None).json()
        self.assertTrue(legacy['supports_parallel_chunks'])
        self.assertEqual(legacy['max_parallel_chunks'], 3)
        self.assertEqual(legacy['chunk_mode'], 'sequential')
        self.assertNotIn('received_ranges', legacy)
        parallel = self.session_create().json()
        self.assertEqual(parallel['chunk_mode'], 'parallel')
        self.assertEqual(parallel['received_ranges'], [])
        self.assertEqual(parallel['received_bytes'], 0)
        # Only a JSON boolean opts in.
        self.assertEqual(self.session_create(parallel='true').json()['chunk_mode'], 'sequential')

    def test_kill_switch_keeps_new_receipts_sequential(self):
        with self.settings(UPLOAD_RESUMABLE_PARALLEL_ENABLED=False):
            body = self.session_create().json()
        self.assertEqual(body['chunk_mode'], 'sequential')
        self.assertFalse(body['supports_parallel_chunks'])

    def test_api_receipt_can_opt_in_and_replay_keeps_its_original_mode(self):
        first = self.create(parallel=True)
        self.assertEqual(first.status_code, 201)
        self.assertEqual(first.json()['chunk_mode'], 'parallel')
        replay = self.create(parallel=False)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json()['chunk_mode'], 'parallel')


class LegacySequentialProtocolTests(ParallelFixture, TestCase):
    """Replays exactly what SDK 0.2.2/0.2.3 and the previous web app send."""

    def test_old_api_client_flow_is_unchanged(self):
        data = b'abcdefgh'
        created = self.create(data=data)
        self.assertEqual(created.status_code, 201)
        body = created.json()
        for key in ('upload_id', 'status', 'offset', 'size_bytes', 'chunk_max_bytes', 'expires_at', 'task_id',
                    'job_id', 'sha256'):
            self.assertIn(key, body)
        identifier = body['upload_id']
        self.assertEqual(self.chunk(identifier, 4, data[4:]).status_code, 409)  # out of order still rejected
        first = self.chunk(identifier, 0, data[:4])
        self.assertEqual((first.status_code, first.json()['offset'], first['Upload-Offset']), (200, 4, '4'))
        stale = self.chunk(identifier, 0, data[:4])
        self.assertEqual((stale.status_code, stale['Upload-Offset']), (409, '4'))
        head = self.head(identifier)
        self.assertEqual((head.status_code, head['Upload-Offset'], head['Upload-Status']), (204, '4', 'receiving'))
        self.assertEqual(self.chunk(identifier, 4, data[4:]).status_code, 200)
        done = self.complete(identifier)
        self.assertEqual(done.status_code, 202)
        self.assertEqual(done.json()['status'], 'pending')
        job = UploadJob.objects.get(pk=done.json()['upload_id'])
        self.assertEqual(job.verification_evidence['server_sha256'], hashlib.sha256(data).hexdigest())
        self.assertEqual(self.complete(identifier).status_code, 202)

    def test_old_browser_flow_without_digest_is_unchanged(self):
        identifier = self.session_create(parallel=None).json()['upload_id']
        self.assertEqual(self.session_chunk(identifier, 0, DATA[:4]).status_code, 200)
        self.assertEqual(self.session_chunk(identifier, 8, DATA[8:]).status_code, 409)
        self.assertEqual(self.session_chunk(identifier, 4, DATA[4:8]).status_code, 200)
        self.assertEqual(self.session_chunk(identifier, 8, DATA[8:]).status_code, 200)
        response = self.session_complete(identifier)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(staged_bytes(UploadJob.objects.get()), DATA)


class ParallelChunkTests(ParallelFixture, TestCase):
    def receipt(self):
        return self.session_create().json()['upload_id']

    def test_out_of_order_chunks_assemble_identical_bytes_and_finalize_with_digest(self):
        identifier = self.receipt()
        for start, end in [(7, 10), (0, 3), (3, 7)]:
            response = self.session_chunk(identifier, start, DATA[start:end])
            self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual((body['offset'], body['received_bytes'], body['received_ranges']), (10, 10, [[0, 10]]))
        response = self.session_complete(identifier, hashlib.sha256(DATA).hexdigest())
        self.assertEqual(response.status_code, 202, response.content)
        job = UploadJob.objects.get()
        self.assertEqual(staged_bytes(job), DATA)
        self.assertEqual(job.staged_object.sha256, hashlib.sha256(DATA).hexdigest())
        upload = ResumableUpload.objects.get(pk=identifier)
        self.assertEqual(upload.status, ResumableUpload.STATUS_COMPLETED)
        self.assertFalse(os.path.exists(upload.receipt_path))

    def test_chunks_of_different_sizes_are_accepted(self):
        identifier = self.receipt()
        for start, end in [(0, 1), (5, 9), (1, 5), (9, 10)]:
            self.assertEqual(self.session_chunk(identifier, start, DATA[start:end]).status_code, 200)
        self.assertEqual(self.session_complete(identifier).status_code, 202)
        self.assertEqual(staged_bytes(UploadJob.objects.get()), DATA)

    def test_retried_chunk_is_idempotent_and_never_rewritten(self):
        identifier = self.receipt()
        self.assertEqual(self.session_chunk(identifier, 4, DATA[4:8]).status_code, 200)
        version = ResumableUpload.objects.get(pk=identifier).range_version
        with patch('files.parallel_chunks.write_at') as write:
            retry = self.session_chunk(identifier, 4, DATA[4:8])
            inner = self.session_chunk(identifier, 5, DATA[5:7])
        write.assert_not_called()
        self.assertEqual((retry.status_code, retry.json()['chunk']), (200, 'duplicate'))
        self.assertEqual(inner.status_code, 200)
        self.assertEqual(ResumableUpload.objects.get(pk=identifier).range_version, version)

    def test_partially_overlapping_and_invalid_ranges_are_rejected(self):
        identifier = self.receipt()
        self.assertEqual(self.session_chunk(identifier, 2, DATA[2:6]).status_code, 200)
        overlap = self.session_chunk(identifier, 4, DATA[4:8])
        self.assertEqual((overlap.status_code, overlap.json()['code']), (409, 'range_conflict'))
        self.assertEqual(self.session_chunk(identifier, 0, DATA[0:3]).json()['code'], 'range_conflict')
        self.assertEqual(self.session_chunk(identifier, -1, b'x').status_code, 400)
        self.assertEqual(self.session_chunk(identifier, 9, b'xy').status_code, 413)
        self.assertEqual(self.session_chunk(identifier, 0, b'abcde').status_code, 400)  # above chunk_max_bytes
        missing_offset = self.client.patch(SESSION_ROOT + identifier + '/', data=b'x',
                                           content_type='application/offset+octet-stream')
        self.assertEqual(missing_offset.status_code, 400)
        self.assertEqual(ResumableUpload.objects.get(pk=identifier).received_ranges, [[2, 6]])

    def test_finalize_with_a_missing_chunk_is_rejected_and_reports_ranges(self):
        identifier = self.receipt()
        self.session_chunk(identifier, 0, DATA[:4])
        self.session_chunk(identifier, 6, DATA[6:])
        response = self.session_complete(identifier)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['received_ranges'], [[0, 4], [6, 10]])
        self.assertFalse(UploadJob.objects.exists())
        self.assertEqual(ResumableUpload.objects.get(pk=identifier).status, ResumableUpload.STATUS_RECEIVING)

    def test_finalize_with_a_hash_mismatch_is_rejected_and_resets_the_receipt(self):
        identifier = self.receipt()
        for start in (0, 4, 8):
            self.session_chunk(identifier, start, DATA[start:start + 4])
        response = self.session_complete(identifier, hashlib.sha256(b'other').hexdigest())
        self.assertEqual((response.status_code, response.json()['code']), (409, 'checksum_mismatch'))
        upload = ResumableUpload.objects.get(pk=identifier)
        self.assertEqual((upload.received_ranges, upload.received_size_bytes, upload.status),
                         ([], 0, ResumableUpload.STATUS_RECEIVING))
        self.assertFalse(UploadJob.objects.exists())
        self.assertFalse(StagedObject.objects.exists())
        # The same receipt then accepts a clean resend.
        for start in (8, 0, 4):
            self.assertEqual(self.session_chunk(identifier, start, DATA[start:start + 4]).status_code, 200)
        self.assertEqual(self.session_complete(identifier, hashlib.sha256(DATA).hexdigest()).status_code, 202)

    def test_invalid_completion_digest_is_rejected_without_side_effects(self):
        identifier = self.receipt()
        response = self.session_complete(identifier, 'not-a-digest')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(ResumableUpload.objects.get(pk=identifier).status, ResumableUpload.STATUS_RECEIVING)

    def test_finalize_detects_lost_receipt_bytes_and_keeps_only_bytes_on_disk(self):
        identifier = self.receipt()
        for start in (0, 4, 8):
            self.session_chunk(identifier, start, DATA[start:start + 4])
        upload = ResumableUpload.objects.get(pk=identifier)
        with open(upload.receipt_path, 'r+b') as handle:
            handle.truncate(5)
        response = self.session_complete(identifier)
        self.assertEqual(response.status_code, 409)
        upload.refresh_from_db()
        self.assertEqual((upload.received_ranges, upload.received_size_bytes), ([[0, 5]], 5))

    def test_resume_listing_and_receipt_details_report_received_ranges(self):
        identifier = self.receipt()
        self.session_chunk(identifier, 4, DATA[4:8])
        sequential = self.session_create(parallel=None).json()['upload_id']
        listing = self.client.get(SESSION_ROOT)
        self.assertEqual(listing.status_code, 200)
        receipts = {item['upload_id']: item for item in listing.json()['receipts']}
        self.assertEqual(set(receipts), {identifier, sequential})
        self.assertEqual((receipts[identifier]['received_bytes'], receipts[identifier]['filename']), (4, 'movie.bin'))
        detail = self.client.get(SESSION_ROOT + identifier + '/')
        self.assertEqual(detail.json()['received_ranges'], [[4, 8]])
        head = self.client.head(SESSION_ROOT + identifier + '/')
        self.assertEqual((head['Upload-Chunk-Mode'], head['Upload-Received-Bytes'], head['Upload-Offset']),
                         ('parallel', '4', '0'))
        # Other accounts and API keys see nothing.
        self.assertEqual(Client().get(SESSION_ROOT).status_code, 302)
        other = Client()
        other.force_login(self.other)
        self.assertEqual(other.get(SESSION_ROOT).json()['receipts'], [])
        self.assertEqual(other.get(SESSION_ROOT + identifier + '/').status_code, 404)
        self.assertEqual(self.client.get(API_ROOT, HTTP_X_API_KEY=self.raw).json()['receipts'], [])

    def test_completed_and_expired_receipts_are_not_listed(self):
        done = self.receipt()
        for start in (0, 4, 8):
            self.session_chunk(done, start, DATA[start:start + 4])
        self.session_complete(done)
        stale = self.receipt()
        ResumableUpload.objects.filter(pk=stale).update(expires_at=timezone.now())
        self.assertEqual(self.client.get(SESSION_ROOT).json()['receipts'], [])

    def test_owner_can_discard_unfinished_bytes_but_not_an_accepted_upload(self):
        identifier = self.receipt()
        self.session_chunk(identifier, 0, DATA[:4])
        path = ResumableUpload.objects.get(pk=identifier).receipt_path
        other = Client()
        other.force_login(self.other)
        self.assertEqual(other.delete(SESSION_ROOT + identifier + '/').status_code, 404)
        self.assertEqual(self.client.delete(SESSION_ROOT + identifier + '/').status_code, 204)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.session_chunk(identifier, 4, DATA[4:8]).status_code, 410)
        done = self.receipt()
        for start in (0, 4, 8):
            self.session_chunk(done, start, DATA[start:start + 4])
        self.session_complete(done)
        self.assertEqual(self.client.delete(SESSION_ROOT + done + '/').status_code, 409)

    def test_server_enforces_its_parallel_limit_and_in_flight_reservations(self):
        identifier = self.receipt()
        future = time.time() + 60
        ResumableUpload.objects.filter(pk=identifier).update(inflight_ranges=[[0, 2, 'a', future]])
        in_flight = self.session_chunk(identifier, 1, DATA[1:3])
        self.assertEqual((in_flight.status_code, in_flight.json()['code'], in_flight['Retry-After']),
                         (409, 'range_in_flight', '1'))
        ResumableUpload.objects.filter(pk=identifier).update(
            inflight_ranges=[[0, 1, 'a', future], [1, 2, 'b', future], [2, 3, 'c', future]])
        busy = self.session_chunk(identifier, 6, DATA[6:8])
        self.assertEqual((busy.status_code, busy.json()['code'], busy['Retry-After']),
                         (429, 'too_many_parallel_chunks', '1'))
        # Expired reservations (a crashed request) never block progress.
        ResumableUpload.objects.filter(pk=identifier).update(
            inflight_ranges=[[0, 4, 'a', time.time() - 1]] * 3)
        self.assertEqual(self.session_chunk(identifier, 0, DATA[:4]).status_code, 200)
        self.assertEqual(ResumableUpload.objects.get(pk=identifier).inflight_ranges, [])

    def test_a_failed_write_releases_its_reservation(self):
        identifier = self.receipt()
        with patch('files.parallel_chunks.write_at', side_effect=OSError('disk error')):
            with self.assertRaises(OSError):
                self.session_chunk(identifier, 0, DATA[:4])
        upload = ResumableUpload.objects.get(pk=identifier)
        self.assertEqual((upload.inflight_ranges, upload.received_ranges), ([], []))
        with patch('files.parallel_chunks.has_room', return_value=False):
            self.assertEqual(self.session_chunk(identifier, 0, DATA[:4]).status_code, 507)
        self.assertEqual(ResumableUpload.objects.get(pk=identifier).inflight_ranges, [])

    def test_expired_receipt_rejects_parallel_chunks(self):
        identifier = self.receipt()
        ResumableUpload.objects.filter(pk=identifier).update(expires_at=timezone.now())
        self.assertEqual(self.session_chunk(identifier, 0, DATA[:4]).status_code, 410)

    def test_api_parallel_flow_with_up_front_digest(self):
        data = b'abcdefghij'
        identifier = self.create(data=data, parallel=True).json()['upload_id']
        for start in (8, 4, 0):
            self.assertEqual(self.chunk(identifier, start, data[start:start + 4]).status_code, 200)
        self.assertEqual(self.complete(identifier).status_code, 202)
        self.assertEqual(staged_bytes(UploadJob.objects.get()), data)

    def test_api_parallel_mismatch_resets(self):
        data = b'abcdefghij'
        identifier = self.create(data=data, parallel=True).json()['upload_id']
        for start in (8, 4, 0):
            self.chunk(identifier, start, b'XXXX'[:len(data[start:start + 4])])
        response = self.complete(identifier)
        self.assertEqual((response.status_code, response.json()['code']), (409, 'checksum_mismatch'))
        self.assertEqual(ResumableUpload.objects.get(pk=identifier).received_ranges, [])


class ParallelChunkServiceTests(ParallelFixture, TestCase):
    """Deterministic interleavings of the reserve -> write -> commit protocol."""

    def setUp(self):
        super().setUp()
        self.identifier = self.session_create().json()['upload_id']
        self.receipts = ResumableUpload.objects.filter(user=self.user)

    def test_interleaved_commits_never_lose_a_range(self):
        first = parallel_chunks.reserve(self.receipts, self.identifier, 0, 4, max_parallel=3)
        second = parallel_chunks.reserve(self.receipts, self.identifier, 4, 8, max_parallel=3)
        self.assertEqual((first.outcome, second.outcome), ('reserved', 'reserved'))
        parallel_chunks.commit(self.receipts, self.identifier, second.token, 4, 8)
        parallel_chunks.commit(self.receipts, self.identifier, first.token, 0, 4)
        upload = ResumableUpload.objects.get(pk=self.identifier)
        self.assertEqual((upload.received_ranges, upload.received_size_bytes, upload.inflight_ranges),
                         ([[0, 8]], 8, []))

    def test_stale_writer_cannot_overwrite_a_newer_state(self):
        reservation = parallel_chunks.reserve(self.receipts, self.identifier, 0, 4, max_parallel=3)
        stale = ResumableUpload.objects.get(pk=self.identifier)
        parallel_chunks.commit(self.receipts, self.identifier, reservation.token, 0, 4)
        self.assertFalse(parallel_chunks._swap(self.receipts, stale, received_ranges=[]))
        self.assertEqual(ResumableUpload.objects.get(pk=self.identifier).received_ranges, [[0, 4]])

    def test_commit_after_reset_is_discarded(self):
        reservation = parallel_chunks.reserve(self.receipts, self.identifier, 0, 4, max_parallel=3)
        ResumableUpload.objects.filter(pk=self.identifier).update(inflight_ranges=[], range_version=99)
        self.assertIsNone(parallel_chunks.commit(self.receipts, self.identifier, reservation.token, 0, 4))
        self.assertEqual(ResumableUpload.objects.get(pk=self.identifier).received_ranges, [])

    def test_overlapping_reservations_are_exclusive(self):
        self.assertEqual(parallel_chunks.reserve(self.receipts, self.identifier, 0, 4, max_parallel=3).outcome,
                         'reserved')
        self.assertEqual(parallel_chunks.reserve(self.receipts, self.identifier, 3, 6, max_parallel=3).outcome,
                         'in_flight')

    def test_contention_is_bounded(self):
        with patch('files.parallel_chunks._swap', return_value=False), patch('files.parallel_chunks._backoff'):
            with self.assertRaises(parallel_chunks.ChunkContention):
                parallel_chunks.reserve(self.receipts, self.identifier, 0, 4, max_parallel=3)
            response = self.session_chunk(self.identifier, 0, DATA[:4])
        self.assertEqual((response.status_code, response['Retry-After']), (503, '1'))


class RangeHelperTests(TestCase):
    def test_range_math(self):
        self.assertEqual(parallel_chunks.normalize_ranges([[5, 9], [0, 2], [2, 4], [8, 10], ['x'], [3, 3]]),
                         [[0, 4], [5, 10]])
        self.assertTrue(parallel_chunks.covers([[0, 4]], 1, 3))
        self.assertFalse(parallel_chunks.covers([[0, 4], [5, 8]], 3, 6))
        self.assertEqual(parallel_chunks.contiguous_prefix([[2, 4]]), 0)
        self.assertEqual(parallel_chunks.contiguous_prefix([[0, 4], [6, 7]]), 4)
        self.assertEqual(parallel_chunks.missing_ranges([[2, 4], [6, 7]], 10), [[0, 2], [4, 6], [7, 10]])
        self.assertEqual(parallel_chunks.missing_ranges([[0, 10]], 10), [])
        self.assertEqual(parallel_chunks.clip_ranges([[0, 4], [6, 9]], 7), [[0, 4], [6, 7]])
        self.assertEqual(parallel_chunks.total_bytes([[0, 4], [6, 9]]), 7)

    def test_random_chunk_orders_always_merge_to_full_coverage(self):
        rng = random.Random(7)
        for _ in range(200):
            size = rng.randint(1, 500)
            cuts = sorted(set(rng.sample(range(1, size), min(size - 1, rng.randint(0, 20))) if size > 1 else []))
            bounds = list(zip([0, *cuts], [*cuts, size]))
            rng.shuffle(bounds)
            ranges = []
            for start, end in bounds:
                self.assertFalse(parallel_chunks.overlaps(ranges, start, end))
                ranges = parallel_chunks.merge_range(ranges, start, end)
            self.assertEqual(ranges, [[0, size]])


class ThreadedChunkServiceTests(ParallelFixture, TransactionTestCase):
    """Real threads run reserve -> write -> commit concurrently on every backend.

    Each individual database statement is serialized by a lock (in-memory
    SQLite cannot run concurrent writers at all), but threads interleave
    freely between statements, which is exactly where lost updates happen.
    File writes run truly in parallel.
    """

    def test_threads_interleaving_between_statements_never_lose_or_duplicate_bytes(self):
        data = bytes(random.Random(5).randrange(256) for _ in range(64))
        identifier = self.session_create(data=data).json()['upload_id']
        upload = ResumableUpload.objects.get(pk=identifier)
        bounds = [(start, min(start + 4, len(data))) for start in range(0, len(data), 4)]
        work = bounds + bounds[::3]
        lock = Lock()
        original_read, original_swap = parallel_chunks._read, parallel_chunks._swap

        def locked_read(*args, **kwargs):
            with lock:
                return original_read(*args, **kwargs)

        def locked_swap(*args, **kwargs):
            with lock:
                return original_swap(*args, **kwargs)

        receipts = ResumableUpload.objects.all()
        barrier = Barrier(len(work))
        writes = []

        def send(bound):
            start, end = bound
            barrier.wait(timeout=20)
            try:
                for _ in range(2000):
                    reservation = parallel_chunks.reserve(receipts, identifier, start, end, max_parallel=3)
                    if reservation.outcome == 'duplicate':
                        return 'duplicate'
                    if reservation.outcome == 'reserved':
                        parallel_chunks.write_at(upload.receipt_path, start, data[start:end])
                        writes.append((start, end))
                        assert parallel_chunks.commit(receipts, identifier, reservation.token, start, end)
                        return 'written'
                    assert reservation.outcome in ('in_flight', 'busy'), reservation.outcome
                    time.sleep(0.001)
                return 'gave-up'
            finally:
                connections.close_all()

        with patch('files.parallel_chunks._read', locked_read), patch('files.parallel_chunks._swap', locked_swap):
            with ThreadPoolExecutor(max_workers=len(work)) as pool:
                outcomes = list(pool.map(send, work))
        self.assertNotIn('gave-up', outcomes)
        self.assertEqual(sorted(writes), bounds)  # each range written exactly once
        upload.refresh_from_db()
        self.assertEqual((upload.received_ranges, upload.received_size_bytes, upload.inflight_ranges),
                         ([[0, len(data)]], len(data), []))
        with open(upload.receipt_path, 'rb') as handle:
            self.assertEqual(handle.read(), data)


@skipUnless(connection.vendor == 'postgresql', 'Concurrent HTTP writers need a server database')
class ConcurrentParallelChunkTests(ParallelFixture, TransactionTestCase):
    """Real threads hitting the view concurrently, including duplicate retries."""

    def test_concurrent_chunk_writes_produce_identical_bytes(self):
        data = bytes(random.Random(3).randrange(256) for _ in range(40))
        identifier = self.session_create(data=data).json()['upload_id']
        bounds = [(start, min(start + 4, len(data))) for start in range(0, len(data), 4)]
        work = bounds + bounds[:4]  # duplicate retries race their originals
        barrier = Barrier(len(work))
        clients = []
        for _ in work:
            client = Client()
            client.force_login(self.user)
            clients.append(client)

        def send(job):
            (start, end), client = job
            connections.close_all()
            try:
                barrier.wait(timeout=20)
                status = None
                for _ in range(400):
                    try:
                        response = client.patch(SESSION_ROOT + identifier + '/', data=data[start:end],
                                                content_type='application/offset+octet-stream',
                                                HTTP_UPLOAD_OFFSET=str(start))
                    except OperationalError:
                        # Shared-cache in-memory SQLite (tests only) raises "table is
                        # locked" from unrelated middleware writes; PostgreSQL does not.
                        time.sleep(0.005)
                        continue
                    status = response.status_code
                    if status == 200:
                        return 200
                    self.assertIn(status, (409, 429, 503), response.content)
                    time.sleep(0.005)
                return status
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(work)) as pool:
            statuses = list(pool.map(send, zip(work, clients)))
        self.assertEqual(set(statuses), {200})
        upload = ResumableUpload.objects.get(pk=identifier)
        self.assertEqual((upload.received_ranges, upload.received_size_bytes, upload.inflight_ranges),
                         ([[0, len(data)]], len(data), []))
        with open(upload.receipt_path, 'rb') as handle:
            self.assertEqual(handle.read(), data)
        response = self.session_complete(identifier, hashlib.sha256(data).hexdigest())
        self.assertEqual(response.status_code, 202, response.content)
        self.assertEqual(staged_bytes(UploadJob.objects.get()), data)
