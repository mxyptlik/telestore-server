"""Split uploads (Stage 2): the window scheduler and the client against a fake server."""
import json
import threading
from hashlib import sha256
from uuid import uuid4

import pytest
import responses

from telestore import TeleStoreClient, UploadError
from telestore.adaptive import take_window_piece

ENDPOINT = 'https://example.test/files/upload/api/resumable/'

# Shared with frontend/tests/lib/adaptiveUpload.test.ts ("[INV-PRT-006] window golden trace").
WINDOW_GOLDEN_STEPS = [
    # (window_end, chunk_size)
    (128, 50), (128, 50), (128, 50), (128, 50),   # fill the window: 0-50, 50-100, 100-128, then blocked
    (192, 50), (192, 50),                          # window moved: 128-178, 178-192
    (None, 100), (None, 100), (None, 100),         # no window: 192-292, 292-300, done
]
WINDOW_GOLDEN_MISSING = [[0, 40], [40, 300]]
WINDOW_GOLDEN_PIECES = [
    [0, 40], [40, 90], [90, 128], None, [128, 178], [178, 192], [192, 292], [292, 300], None,
]


def run_window_golden():
    missing = WINDOW_GOLDEN_MISSING
    pieces = []
    for window_end, chunk in WINDOW_GOLDEN_STEPS:
        piece, missing = take_window_piece(missing, window_end, chunk)
        pieces.append(list(piece) if piece else None)
    return pieces


def test_INV_PRT_006_window_golden_trace_matches_the_browser():
    assert run_window_golden() == WINDOW_GOLDEN_PIECES


def test_window_piece_never_crosses_the_window_and_prefers_lowest_offsets():
    piece, rest = take_window_piece([[10, 20], [30, 90]], 35, 100)
    assert piece == (10, 20) and rest == [[30, 90]]
    piece, rest = take_window_piece(rest, 35, 100)
    assert piece == (30, 35) and rest == [[35, 90]]
    assert take_window_piece(rest, 35, 100)[0] is None
    assert take_window_piece([], None, 10) == (None, [])


class SplitServer:
    """A server that grants split receipts and refuses chunks beyond its window
    with 429 part_window_full. Its "workers" store received parts in order
    whenever the client looks at the receipt (GET), so the window moves only
    while the client waits."""

    def __init__(self, data, *, part=16, window=1, chunk_max=8):
        self.data, self.part, self.window, self.chunk_max = data, part, window, chunk_max
        self.identifier = str(uuid4())
        self.url = ENDPOINT + self.identifier + '/'
        self.ranges = []
        self.status = 'receiving'
        self.refused = 0
        self.patches = []
        self.polls = 0
        self.created = None
        self.stored = 0

    def received(self, start, end):
        covered = sorted(self.ranges)
        cursor = start
        for s, e in covered:
            if s <= cursor < e:
                cursor = e
        return cursor >= end

    def window_end(self):
        return min(len(self.data), (self.stored + self.window) * self.part)

    def store_ready_parts(self):
        while self.stored * self.part < len(self.data) and self.received(
                self.stored * self.part, min(len(self.data), (self.stored + 1) * self.part)):
            self.stored += 1

    def merged(self):
        out = []
        for s, e in sorted(self.ranges):
            if out and s <= out[-1][1]:
                out[-1][1] = max(out[-1][1], e)
            else:
                out.append([s, e])
        return out

    def receipt(self):
        merged = self.merged()
        value = {'upload_id': self.identifier, 'status': self.status,
                 'offset': merged[0][1] if merged and merged[0][0] == 0 else 0,
                 'size_bytes': len(self.data), 'chunk_max_bytes': self.chunk_max,
                 'sha256': sha256(self.data).hexdigest(), 'task_id': None, 'job_id': None,
                 'supports_parallel_chunks': True, 'max_parallel_chunks': 2, 'chunk_mode': 'split',
                 'received_ranges': merged, 'received_bytes': sum(e - s for s, e in merged),
                 'part_size': self.part, 'part_window': self.window, 'window_end': self.window_end(),
                 'parts_stored': 0, 'parts_failed': 0, 'expires_at': '2099-01-01T00:00:00Z'}
        if self.status == 'completed':
            value['file_id'] = 'tsp_abc'
        return value

    def install(self):
        responses.add_callback(responses.POST, ENDPOINT, callback=self.create)
        responses.add_callback(responses.PATCH, self.url, callback=self.patch)
        responses.add_callback(responses.GET, self.url, callback=self.get)
        responses.add_callback(responses.POST, self.url + 'complete/', callback=self.complete)
        return self

    def create(self, request):
        self.created = json.loads(request.body)
        return 201, {}, json.dumps(self.receipt())

    def patch(self, request):
        start = int(request.headers['Upload-Offset'])
        body = request.body
        self.patches.append((start, len(body)))
        if start + len(body) > self.window_end() and not self.received(start, start + len(body)):
            self.refused += 1
            return 429, {'Retry-After': '0'}, json.dumps({**self.receipt(), 'code': 'part_window_full'})
        assert body == self.data[start:start + len(body)]
        self.ranges.append([start, start + len(body)])
        return 200, {}, json.dumps(self.receipt())

    def get(self, request):
        self.store_ready_parts()
        if self.status == 'finalizing':
            self.polls += 1
            if self.polls >= 2:
                self.status = 'completed'
        return 200, {}, json.dumps(self.receipt())

    def complete(self, request):
        assert self.merged() == [[0, len(self.data)]]
        self.status = 'finalizing'
        return 202, {}, json.dumps(self.receipt())


def client():
    sdk = TeleStoreClient(api_key='sk-test', base_url='https://example.test')
    sdk.poll_interval = 0
    return sdk


@responses.activate
def test_split_upload_respects_the_window_and_waits_for_the_ready_file(monkeypatch):
    monkeypatch.setattr('telestore.client.time.sleep', lambda seconds: None)
    data = bytes(range(256)) * 2
    server = SplitServer(data).install()
    result = client().upload_resumable(data, filename='big.bin', idempotency_key=str(uuid4()), split=True)
    assert result.file_id == 'tsp_abc'
    assert result.download_url == 'https://example.test/files/download/tsp_abc/'
    assert server.created['split'] is True and server.created['parallel'] is True
    assert server.refused == 0  # the client never sent beyond the advertised window
    assert server.merged() == [[0, len(data)]]


@responses.activate
def test_replies_arriving_out_of_order_do_not_end_the_upload_early(monkeypatch):
    # Two chunks in flight: the reply handled last can describe the older state.
    monkeypatch.setattr('telestore.client.time.sleep', lambda seconds: None)
    data = bytes(range(64))
    server = SplitServer(data, part=16, window=4).install()
    receipt, patch, late = server.receipt, server.patch, []

    def reordered(request):
        before = receipt()
        status, headers, body = patch(request)
        if server.merged() == [[0, len(data)]] and not late:
            late.append(True)
            body = json.dumps(before)
        return status, headers, body
    responses.remove(responses.PATCH, server.url)
    responses.add_callback(responses.PATCH, server.url, callback=reordered)
    result = client().upload_resumable_async(data, idempotency_key=str(uuid4()), split=True)
    assert late and result['status'] == 'completed'
    assert sum(size for _, size in server.patches) == len(data)  # nothing was sent twice


@responses.activate
def test_window_refusals_are_waited_out_not_counted_as_failures(monkeypatch):
    monkeypatch.setattr('telestore.client.time.sleep', lambda seconds: None)
    data = bytes(range(200))
    server = SplitServer(data, part=10, window=1, chunk_max=5).install()
    # Lie in the first receipt: advertise no window, so the client hits refusals.
    original = server.receipt
    server.receipt = lambda: {k: v for k, v in original().items() if k != 'window_end'}
    result = client().upload_resumable_async(data, idempotency_key=str(uuid4()), split=True)
    assert result['status'] == 'completed' and result['file_id'] == 'tsp_abc'
    assert server.refused > 8  # more refusals than the failure limit, yet it finished


@responses.activate
def test_failed_split_upload_raises_with_the_upload_key(monkeypatch):
    monkeypatch.setattr('telestore.client.time.sleep', lambda seconds: None)
    data = bytes(range(32))
    server = SplitServer(data).install()

    def failing_complete(request):
        server.status = 'failed'
        return 409, {}, json.dumps({**server.receipt(), 'error_code': 'checksum_mismatch'})
    responses.remove(responses.POST, server.url + 'complete/')
    responses.add_callback(responses.POST, server.url + 'complete/', callback=failing_complete)
    key = str(uuid4())
    with pytest.raises(UploadError) as error:
        client().upload_resumable_async(data, idempotency_key=key, split=True)
    assert error.value.idempotency_key == key


def test_without_split_large_files_are_still_rejected_locally():
    from unittest.mock import patch
    from telestore import FileSizeError
    with patch('telestore.client.get_file_size', return_value=3 * 1024 ** 3), pytest.raises(FileSizeError):
        client().upload_resumable_async(b'x')


@responses.activate
def test_parallel_chunk_responses_arriving_out_of_order_do_not_fail_the_upload(monkeypatch):
    """The receipt of the first of two parallel chunks may be read last. It is older and says
    bytes are missing, although the server has them all: the upload must still finish."""
    monkeypatch.setattr('telestore.client.time.sleep', lambda seconds: None)
    data = bytes(range(16))
    server = SplitServer(data).install()  # one part, two 8-byte chunks in parallel
    both_received = threading.Event()
    older_chunk_seen = threading.Event()

    def patch(request):
        if int(request.headers['Upload-Offset']) == 0:
            answer = server.patch(request)  # this receipt says 8 of 16 bytes
            older_chunk_seen.set()
            assert both_received.wait(10)
            threading.Event().wait(0.3)     # let the client process the newer receipt first
            return answer
        assert older_chunk_seen.wait(10)
        answer = server.patch(request)
        both_received.set()
        return answer
    responses.remove(responses.PATCH, server.url)
    responses.add_callback(responses.PATCH, server.url, callback=patch)
    result = client().upload_resumable(data, filename='big.bin', idempotency_key=str(uuid4()), split=True)
    assert result.file_id == 'tsp_abc'
