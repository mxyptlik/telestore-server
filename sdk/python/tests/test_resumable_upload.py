from hashlib import sha256
from io import BytesIO
import json
from uuid import uuid4
from unittest.mock import patch

import pytest
import requests
import responses

from telestore import TeleStoreClient, UploadError, FileSizeError


ENDPOINT = 'https://example.test/files/upload/api/resumable/'
IDENTIFIER = str(uuid4())
KEY = str(uuid4())
DATA = b'abcd1234'
DIGEST = sha256(DATA).hexdigest()
RECEIPT_URL = ENDPOINT + IDENTIFIER + '/'


def receipt(offset=0, status='receiving', **updates):
    value = {'upload_id': IDENTIFIER, 'status': status, 'offset': offset,
             'size_bytes': len(DATA), 'chunk_max_bytes': 4, 'sha256': DIGEST,
             'task_id': None, 'job_id': None}
    value.update(updates)
    return value


def head(offset, status='receiving', task='', job=''):
    return {'Upload-Offset': str(offset), 'Upload-Length': str(len(DATA)), 'Upload-Status': status,
            'Upload-Task-Id': task, 'Upload-Job-Id': job, 'Upload-Chunk-Max-Bytes': '4',
            'Upload-SHA256': DIGEST}


def client():
    return TeleStoreClient(api_key='sk-test', base_url='https://example.test')


@responses.activate
def test_resumable_upload_respects_server_chunk_bound_and_stream_position():
    source = BytesIO(DATA)
    source.seek(3)
    responses.post(ENDPOINT, status=201, json=receipt())
    responses.patch(RECEIPT_URL, json=receipt(4))
    responses.patch(RECEIPT_URL, json=receipt(8))
    responses.post(RECEIPT_URL + 'complete/', status=202,
                   json=receipt(8, 'completed', task_id='task', job_id=42))
    result = client().upload_resumable_async(source, filename='data.bin', idempotency_key=KEY)
    assert source.tell() == 3
    assert result == {'status': 'pending', 'task_id': 'task', 'upload_id': 42, 'idempotency_key': KEY}
    assert json.loads(responses.calls[0].request.body)['sha256'] == DIGEST
    assert responses.calls[0].request.headers['Idempotency-Key'] == KEY
    assert [c.request.body for c in responses.calls if c.request.method == 'PATCH'] == [b'abcd', b'1234']
    assert [c.request.headers['Upload-Offset'] for c in responses.calls if c.request.method == 'PATCH'] == ['0', '4']


@responses.activate
def test_lost_create_and_chunk_acknowledgments_recover_same_receipt():
    responses.post(ENDPOINT, body=requests.ConnectionError())
    responses.post(ENDPOINT, status=200, json=receipt())
    responses.patch(RECEIPT_URL, body=requests.ReadTimeout())
    responses.head(RECEIPT_URL, status=204, headers=head(4))
    responses.patch(RECEIPT_URL, status=409, json=receipt(8))
    responses.head(RECEIPT_URL, status=204, headers=head(8))
    responses.post(RECEIPT_URL + 'complete/', body=requests.ReadTimeout())
    responses.head(RECEIPT_URL, status=204, headers=head(8, 'completed', 'task', '42'))
    result = client().upload_resumable_async(DATA, idempotency_key=KEY)
    assert result['task_id'] == 'task'
    creation = [c.request for c in responses.calls if c.request.url == ENDPOINT]
    assert len(creation) == 2
    assert all(c.headers['Idempotency-Key'] == KEY for c in creation)
    assert [c.request.body for c in responses.calls if c.request.method == 'PATCH'] == [b'abcd', b'1234']


@responses.activate
def test_creation_replay_resumes_authoritative_offset():
    responses.post(ENDPOINT, status=200, json=receipt(4))
    responses.patch(RECEIPT_URL, json=receipt(8))
    responses.post(RECEIPT_URL + 'complete/', status=202,
                   json={'status': 'pending', 'task_id': 'task', 'upload_id': 42})
    assert client().upload_resumable_async(DATA, idempotency_key=KEY)['upload_id'] == 42
    assert responses.calls[1].request.body == b'1234'


@responses.activate
def test_no_progress_is_bounded_and_keeps_key():
    responses.post(ENDPOINT, status=201, json=receipt())
    for _ in range(3):
        responses.patch(RECEIPT_URL, body=requests.ReadTimeout())
        responses.head(RECEIPT_URL, status=204, headers=head(0))
    with pytest.raises(UploadError) as error:
        client().upload_resumable_async(DATA, idempotency_key=KEY)
    assert error.value.idempotency_key == KEY
    assert len(responses.calls) == 7


@pytest.mark.parametrize('invalid', [
    {'sha256': '0' * 64}, {'offset': -1}, {'offset': 9},
    {'size_bytes': 9}, {'chunk_max_bytes': 0}, {'status': 'invalid'}, {'upload_id': 'not-a-uuid'},
])
@responses.activate
def test_invalid_receipt_never_sends_bytes(invalid):
    responses.post(ENDPOINT, status=201, json=receipt(**invalid))
    with pytest.raises(UploadError) as error:
        client().upload_resumable_async(DATA, idempotency_key=KEY)
    assert error.value.idempotency_key == KEY
    assert len(responses.calls) == 1


@responses.activate
def test_completed_replay_poll_failure_preserves_task_and_key():
    responses.post(ENDPOINT, status=200, json=receipt(8, 'completed', task_id='task', job_id=42))
    sdk = client()
    sdk.upload_wait_timeout = 0
    with pytest.raises(UploadError) as error:
        sdk.upload_resumable(DATA, idempotency_key=KEY)
    assert error.value.task_id == 'task'
    assert error.value.idempotency_key == KEY


@responses.activate
def test_invalid_size_or_chunk_size_no_network_requests():
    sdk = client()
    for size in (0, 2 * 1024 ** 3 + 1):
        with patch('telestore.client.get_file_size', return_value=size), pytest.raises(FileSizeError):
            sdk.upload_resumable_async(DATA)
    for size in (0, 8 * 1024 ** 2 + 1, True):
        with pytest.raises(ValueError):
            sdk.upload_resumable_async(DATA, chunk_size=size)
    assert not responses.calls


@responses.activate
def test_checksum_mismatch_does_not_resend_chunks_or_open_new_receipt():
    responses.post(ENDPOINT, status=200, json=receipt(8))
    responses.post(RECEIPT_URL + 'complete/', status=409,
                   json={'code': 'checksum_mismatch', 'offset': 0, 'error': 'Checksum mismatch'})
    with pytest.raises(UploadError, match='Checksum mismatch') as error:
        client().upload_resumable_async(DATA, idempotency_key=KEY)
    assert error.value.idempotency_key == KEY
    assert len(responses.calls) == 2


@responses.activate
def test_idempotency_conflict_is_not_retried():
    responses.post(ENDPOINT, status=409, json={'code': 'idempotency_conflict', 'error': 'Key conflict'})
    with pytest.raises(UploadError, match='Key conflict') as error:
        client().upload_resumable_async(DATA, idempotency_key=KEY)
    assert error.value.idempotency_key == KEY
    assert len(responses.calls) == 1


@responses.activate
def test_malformed_completion_preserves_key():
    responses.post(ENDPOINT, status=200, json=receipt(8))
    responses.post(RECEIPT_URL + 'complete/', status=202, json=[])
    with pytest.raises(UploadError) as error:
        client().upload_resumable_async(DATA, idempotency_key=KEY)
    assert error.value.idempotency_key == KEY


@responses.activate
def test_caller_supplied_filename_is_normalized():
    responses.post(ENDPOINT, status=200, json=receipt(8, 'completed', task_id='task', job_id=42))
    client().upload_resumable_async(DATA, filename=r'folder\nested/ data.bin ', idempotency_key=KEY)
    assert json.loads(responses.calls[0].request.body)['filename'] == 'data.bin'


@responses.activate
def test_completion_discovers_truncation_and_recovers_from_saved_offset():
    responses.post(ENDPOINT, status=200, json=receipt(8, 'finalizing'))
    responses.post(RECEIPT_URL + 'complete/', status=409, json=receipt(4))
    responses.head(RECEIPT_URL, status=204, headers=head(4))
    responses.patch(RECEIPT_URL, json=receipt(8))
    responses.post(RECEIPT_URL + 'complete/', status=202,
                   json={'status': 'pending', 'task_id': 'task', 'upload_id': 42})
    assert client().upload_resumable_async(DATA, idempotency_key=KEY)['task_id'] == 'task'
    assert [c.request.body for c in responses.calls if c.request.method == 'PATCH'] == [b'1234']


@responses.activate
def test_malformed_completion_with_task_id_keeps_task_identity():
    responses.post(ENDPOINT, status=200, json=receipt(8))
    responses.post(RECEIPT_URL + 'complete/', status=202,
                   json={'status': 'pending', 'task_id': 'task', 'upload_id': 'bad'})
    with pytest.raises(UploadError) as error:
        client().upload_resumable_async(DATA, idempotency_key=KEY)
    assert error.value.idempotency_key == KEY
    assert error.value.task_id == 'task'


@responses.activate
def test_seekable_stream_that_short_reads_is_supported():
    class ShortStream(BytesIO):
        def read(self, count=-1):
            assert count > 0
            return super().read(min(count, 2))

    source = ShortStream(DATA)
    source.seek(1)
    responses.post(ENDPOINT, status=201, json=receipt())
    responses.patch(RECEIPT_URL, json=receipt(4))
    responses.patch(RECEIPT_URL, json=receipt(8))
    responses.post(RECEIPT_URL + 'complete/', status=202,
                   json={'status': 'pending', 'task_id': 'task', 'upload_id': 42})
    assert client().upload_resumable_async(source, idempotency_key=KEY)['task_id'] == 'task'
    assert source.tell() == 1
    assert [c.request.body for c in responses.calls if c.request.method == 'PATCH'] == [b'abcd', b'1234']
