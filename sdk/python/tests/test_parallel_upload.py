"""Parallel resumable uploads against an in-process fake of the server protocol."""
import json
import threading
import time
from hashlib import sha256
from uuid import uuid4

import pytest
import requests
import responses

from telestore import TeleStoreClient, UploadError
from telestore.client import _missing_ranges

ENDPOINT = 'https://example.test/files/upload/api/resumable/'


class FakeServer:
    """Thread-safe model of a parallel-capable (or legacy) TeleStore server."""

    def __init__(self, data, *, chunk_max=4, max_parallel=3, parallel=True, received=None, delay=0.0):
        self.data = data
        self.identifier = str(uuid4())
        self.url = ENDPOINT + self.identifier + '/'
        self.chunk_max = chunk_max
        self.max_parallel = max_parallel
        self.parallel = parallel
        self.ranges = [list(r) for r in (received or [])]
        self.buffer = bytearray(len(data))
        for start, end in self.ranges:
            self.buffer[start:end] = data[start:end]
        self.delay = delay
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.patches = []
        self.created = []
        self.completed = 0
        self.status = 'receiving'
        self.failures = []  # queued (status, headers, body) or exceptions for PATCH

    def merged(self):
        ranges = sorted(self.ranges)
        out = []
        for start, end in ranges:
            if out and start <= out[-1][1]:
                out[-1][1] = max(out[-1][1], end)
            else:
                out.append([start, end])
        return out

    def receipt(self):
        merged = self.merged()
        offset = merged[0][1] if merged and merged[0][0] == 0 else 0
        value = {'upload_id': self.identifier, 'status': self.status, 'offset': offset,
                 'size_bytes': len(self.data), 'chunk_max_bytes': self.chunk_max,
                 'sha256': sha256(self.data).hexdigest(), 'task_id': None, 'job_id': None,
                 'expires_at': '2099-01-01T00:00:00Z'}
        if self.status == 'completed':
            value.update(task_id='task-1', job_id=7, offset=len(self.data))
        if self.parallel:
            value.update(supports_parallel_chunks=True, max_parallel_chunks=self.max_parallel,
                         chunk_mode='parallel', received_ranges=merged,
                         received_bytes=sum(e - s for s, e in merged))
        return value

    def install(self):
        responses.add_callback(responses.POST, ENDPOINT, callback=self.create)
        responses.add_callback(responses.PATCH, self.url, callback=self.patch)
        responses.add_callback(responses.GET, self.url, callback=self.get)
        responses.add_callback(responses.HEAD, self.url, callback=self.head)
        responses.add_callback(responses.POST, self.url + 'complete/', callback=self.complete)
        return self

    def create(self, request):
        self.created.append(json.loads(request.body))
        return 201, {}, json.dumps(self.receipt())

    def get(self, request):
        with self.lock:
            return 200, {}, json.dumps(self.receipt())

    def head(self, request):
        with self.lock:
            value = self.receipt()
        return 204, {'Upload-Offset': str(value['offset']), 'Upload-Length': str(len(self.data)),
                     'Upload-Status': value['status'], 'Upload-Task-Id': value['task_id'] or '',
                     'Upload-Job-Id': str(value['job_id'] or ''), 'Upload-Chunk-Max-Bytes': str(self.chunk_max),
                     'Upload-SHA256': value['sha256']}, ''

    def patch(self, request):
        start = int(request.headers['Upload-Offset'])
        body = request.body
        with self.lock:
            self.patches.append((start, body))
            if self.failures:
                failure = self.failures.pop(0)
                if isinstance(failure, Exception):
                    raise failure
                if callable(failure):
                    failure = failure()
                status, headers, payload = failure
                return status, headers, json.dumps(payload)
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            time.sleep(self.delay)
            with self.lock:
                if self.status != 'receiving':
                    return 409, {}, json.dumps({**self.receipt(), 'code': 'not_receiving', 'error': 'closed'})
                if not self.parallel and start != self.receipt()['offset']:
                    return 409, {}, json.dumps(self.receipt())
                assert len(body) <= self.chunk_max
                assert body == self.data[start:start + len(body)]
                self.buffer[start:start + len(body)] = body
                self.ranges.append([start, start + len(body)])
                return 200, {}, json.dumps(self.receipt())
        finally:
            with self.lock:
                self.active -= 1

    def complete(self, request):
        with self.lock:
            self.completed += 1
            if self.merged() != [[0, len(self.data)]]:
                return 409, {}, json.dumps({**self.receipt(), 'error': 'Upload is incomplete.'})
            assert bytes(self.buffer) == self.data
            self.status = 'completed'
            return 202, {}, json.dumps({'status': 'pending', 'task_id': 'task-1', 'upload_id': 7})


def client():
    return TeleStoreClient(api_key='sk-test', base_url='https://example.test')


DATA = bytes(range(256)) * 4  # 1 KiB


@responses.activate
def test_parallel_path_sends_concurrently_and_assembles_identical_bytes():
    server = FakeServer(DATA, chunk_max=64, max_parallel=3, delay=0.02).install()
    seen = []
    result = client().upload_resumable_async(DATA, filename='blob.bin', idempotency_key=str(uuid4()),
                                             progress=lambda sent, total: seen.append((sent, total)))
    assert result['status'] == 'pending' and result['task_id'] == 'task-1'
    assert server.created[0]['parallel'] is True
    assert bytes(server.buffer) == DATA
    assert server.completed == 1
    assert 2 <= server.peak <= 3
    assert seen[-1] == (len(DATA), len(DATA))
    assert all(len(body) <= 64 for _, body in server.patches)


@responses.activate
def test_old_server_without_parallel_support_gets_sequential_chunks():
    server = FakeServer(DATA[:16], chunk_max=4, parallel=False).install()
    client().upload_resumable_async(DATA[:16], idempotency_key=str(uuid4()))
    assert server.created[0]['parallel'] is True  # harmless extra field for old servers
    assert [start for start, _ in server.patches] == [0, 4, 8, 12]
    assert server.peak == 1


@pytest.mark.parametrize('options', [{'parallel': False}, {'max_parallel_chunks': 1}])
@responses.activate
def test_escape_hatch_forces_the_sequential_protocol(options):
    server = FakeServer(DATA[:16], chunk_max=4, parallel=False).install()
    client().upload_resumable_async(DATA[:16], idempotency_key=str(uuid4()), **options)
    assert 'parallel' not in server.created[0]
    assert [start for start, _ in server.patches] == [0, 4, 8, 12]


@responses.activate
def test_resume_sends_only_the_missing_ranges():
    data = DATA[:24]
    server = FakeServer(data, chunk_max=4, received=[[0, 4], [12, 20]]).install()
    client().upload_resumable_async(data, idempotency_key=str(uuid4()))
    assert sorted(start for start, _ in server.patches) == [4, 8, 20]
    assert bytes(server.buffer) == data


@responses.activate
def test_retryable_failures_back_off_honour_retry_after_and_recover():
    data = DATA[:16]
    server = FakeServer(data, chunk_max=4).install()
    server.failures = [
        (429, {'Retry-After': '0.05'}, {'code': 'too_many_parallel_chunks', 'error': 'busy'}),
        (503, {}, {'error': 'unavailable'}),
        requests.ConnectionError('reset'),
        (409, {'Retry-After': '0'}, {'code': 'range_in_flight', 'error': 'writing'}),
    ]
    started = time.monotonic()
    client().upload_resumable_async(data, idempotency_key=str(uuid4()))
    assert time.monotonic() - started >= 0.05
    assert bytes(server.buffer) == data
    assert server.completed == 1


@responses.activate
def test_persistent_failures_stop_with_the_upload_key():
    data = DATA[:16]
    server = FakeServer(data, chunk_max=4).install()
    server.failures = [(500, {'Retry-After': '0'}, {'error': 'boom'})] * 50
    key = str(uuid4())
    with pytest.raises(UploadError) as error:
        client().upload_resumable_async(data, idempotency_key=key)
    assert error.value.idempotency_key == key
    assert server.completed == 0


USER_BUSY = (429, {'Retry-After': '0'}, {'code': 'too_many_user_chunks', 'error': 'busy'})


@responses.activate
def test_waiting_for_the_accounts_other_uploads_is_not_a_failure():
    data = DATA[:16]
    server = FakeServer(data, chunk_max=4).install()
    server.failures = [USER_BUSY] * 40  # far beyond the consecutive-failure limit
    client().upload_resumable_async(data, idempotency_key=str(uuid4()))
    assert bytes(server.buffer) == data
    assert server.completed == 1


@responses.activate
def test_waiting_for_the_accounts_other_uploads_ends_eventually(monkeypatch):
    monkeypatch.setattr('telestore.client._USER_BUSY_SECONDS', 0)
    data = DATA[:16]
    server = FakeServer(data, chunk_max=4).install()
    server.failures = [USER_BUSY] * 40
    key = str(uuid4())
    with pytest.raises(UploadError) as error:
        client().upload_resumable_async(data, idempotency_key=key)
    assert error.value.idempotency_key == key


@responses.activate
def test_permanent_rejection_is_raised_immediately():
    data = DATA[:16]
    server = FakeServer(data, chunk_max=4).install()
    server.failures = [(413, {}, {'error': 'Chunk exceeds declared upload size'})] * 4
    key = str(uuid4())
    with pytest.raises(UploadError, match='exceeds') as error:
        client().upload_resumable_async(data, idempotency_key=key)
    assert error.value.idempotency_key == key


@responses.activate
def test_receipt_finalized_elsewhere_is_recovered_without_resending():
    data = DATA[:16]
    server = FakeServer(data, chunk_max=4).install()
    server.status = 'completed'
    server.ranges = [[0, 16]]
    result = client().upload_resumable_async(data, idempotency_key=str(uuid4()))
    assert result['task_id'] == 'task-1'
    assert server.patches == []


@responses.activate
def test_receipt_closed_mid_upload_is_reread_and_completed_job_returned():
    data = DATA[:16]
    server = FakeServer(data, chunk_max=4).install()

    def finalized_by_another_process():
        server.status = 'completed'
        server.ranges = [[0, 16]]
        return 409, {}, {**server.receipt(), 'code': 'not_receiving', 'error': 'closed'}

    server.failures = [finalized_by_another_process]
    result = client().upload_resumable_async(data, idempotency_key=str(uuid4()))
    assert result['task_id'] == 'task-1'
    assert server.completed == 0


@responses.activate
def test_max_parallel_chunks_caps_requests_in_flight():
    server = FakeServer(DATA, chunk_max=32, max_parallel=6, delay=0.02).install()
    client().upload_resumable_async(DATA, idempotency_key=str(uuid4()), max_parallel_chunks=2)
    assert server.peak <= 2
    assert bytes(server.buffer) == DATA


def test_invalid_transfer_options_are_rejected():
    with pytest.raises(ValueError):
        client().upload_resumable_async(DATA, max_parallel_chunks=0)
    with pytest.raises(ValueError):
        client().upload_resumable_async(DATA, chunk_size=9 * 1024 * 1024)


def test_missing_ranges():
    assert _missing_ranges([[2, 4], [6, 7]], 10) == [[0, 2], [4, 6], [7, 10]]
    assert _missing_ranges([], 5) == [[0, 5]]
    assert _missing_ranges([[0, 5]], 5) == []
    assert _missing_ranges('garbage', 3) == [[0, 3]]


@responses.activate
def test_replies_read_out_of_order_do_not_fail_a_finished_upload():
    """Two chunks are in flight and the older reply is read last. It says bytes are missing,
    although the server has them all: nothing may be sent again and the upload must finish."""
    data = DATA[:16]
    server = FakeServer(data, chunk_max=8, max_parallel=2).install()
    first_answered, all_received = threading.Event(), threading.Event()

    def patch(request):
        if int(request.headers['Upload-Offset']) == 0:
            answer = server.patch(request)  # this receipt says 8 of 16 bytes
            first_answered.set()
            assert all_received.wait(10)
            threading.Event().wait(0.3)     # let the client process the newer receipt first
            return answer
        assert first_answered.wait(10)
        answer = server.patch(request)
        all_received.set()
        return answer
    responses.remove(responses.PATCH, server.url)
    responses.add_callback(responses.PATCH, server.url, callback=patch)
    result = client().upload_resumable_async(data, idempotency_key=str(uuid4()))
    assert result['task_id'] == 'task-1' and server.completed == 1
    assert sorted(start for start, _ in server.patches) == [0, 8]
