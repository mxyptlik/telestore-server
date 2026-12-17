import hashlib
from unittest.mock import Mock, patch
import pytest
import requests
import responses
from telestore.client import TeleStoreClient, _partial_path
from telestore.exceptions import DownloadError, UploadError


@responses.activate
def test_upload_transport_failure_exposes_key_for_safe_replay():
    client = TeleStoreClient(api_key='sk-test', base_url='https://example.test')
    endpoint = 'https://example.test/files/upload/'
    responses.post(endpoint, body=requests.ConnectionError('interrupted'))
    responses.post(endpoint, status=202, json={'status': 'pending', 'task_id': 'original'})
    with pytest.raises(UploadError) as caught:
        client.upload_async(b'bytes', filename='object.bin')
    key = caught.value.idempotency_key
    assert key
    accepted = client.upload_async(b'bytes', filename='object.bin', idempotency_key=key)
    assert accepted['task_id'] == 'original'
    assert [call.request.headers['Idempotency-Key'] for call in responses.calls] == [key, key]
    responses.get(f'{endpoint}requests/{key}/', json={'task_id': 'original', 'status': 'pending'})
    assert client.get_upload_request_status(key)['task_id'] == 'original'
    assert responses.calls[-1].request.body is None


@responses.activate
def test_retry_uses_job_endpoint_without_uploading_bytes():
    client = TeleStoreClient(api_key='sk-test', base_url='https://example.test')
    responses.post('https://example.test/files/upload/retry/7/', json={'status': 'pending', 'upload_id': 7, 'task_id': 'new'}, status=202)
    assert client.retry_upload(7)['task_id'] == 'new'
    assert len(responses.calls) == 1
    assert responses.calls[0].request.body is None


def test_wait_timeout_preserves_task_id():
    client = TeleStoreClient(api_key='sk-test', upload_wait_timeout=0)
    with pytest.raises(UploadError) as caught:
        client.wait_for_upload('recover-me')
    assert caught.value.task_id == 'recover-me'


def test_wait_for_upload_honors_server_polling_advice():
    client = TeleStoreClient(api_key='sk-test', poll_interval=1)
    pending = {
        'status': 'pending', 'task_id': 'queued-job', 'upload_id': 7,
        'phase': 'queued', 'next_poll_after_seconds': 6,
    }
    completed = {
        'status': 'success', 'file_id': 'file-7',
        'view_url': 'https://example.test/files/view/file-7/',
        'download_url': 'https://example.test/files/download/file-7/',
    }
    with patch.object(client, 'get_upload_status', side_effect=[pending, completed]), patch('telestore.client.time.sleep') as sleep:
        result = client.wait_for_upload('queued-job')

    assert result.file_id == 'file-7'
    sleep.assert_called_once_with(6)


def test_server_polling_delay_cannot_extend_the_wait_deadline():
    client = TeleStoreClient(api_key='sk-test', upload_wait_timeout=1)
    with patch.object(client, 'get_upload_status', return_value={
        'status': 'pending', 'next_poll_after_seconds': 3600,
    }) as poll, patch('telestore.client.time.monotonic', side_effect=[100, 100, 100.25, 101]), patch(
        'telestore.client.time.sleep',
    ) as sleep:
        with pytest.raises(UploadError) as caught:
            client.wait_for_upload('accepted')

    assert caught.value.task_id == 'accepted'
    poll.assert_called_once_with('accepted')
    sleep.assert_called_once_with(0.75)


@pytest.mark.parametrize(('hint', 'delay'), [('inf', 2), ('nan', 2), (10**400, 2), (3600, 60)])
def test_nonfinite_or_excessive_polling_advice_does_not_break_wait(hint, delay):
    client = TeleStoreClient(api_key='sk-test', upload_wait_timeout=None)
    with patch.object(client, 'get_upload_status', side_effect=[
        {'status': 'pending', 'next_poll_after_seconds': hint},
        {'status': 'success', 'file_id': 'stored', 'view_url': '/view/', 'download_url': '/download/'},
    ]), patch('telestore.client.time.sleep') as sleep:
        assert client.wait_for_upload('accepted').file_id == 'stored'
    sleep.assert_called_once_with(delay)


@pytest.mark.parametrize('body', ['not JSON', '[]', '{"status":"success","upload_id":7}'])
@responses.activate
def test_invalid_polling_response_preserves_task_id(body):
    client = TeleStoreClient(api_key='sk-test', base_url='https://example.test')
    responses.get('https://example.test/files/upload/status/accepted/', body=body, content_type='application/json')
    with pytest.raises(UploadError) as caught:
        client.wait_for_upload('accepted')
    assert caught.value.task_id == 'accepted'


@pytest.mark.parametrize('body', ['not JSON', '[]', '{"status":"pending"}'])
@responses.activate
def test_invalid_upload_receipt_preserves_replay_key(body):
    client = TeleStoreClient(api_key='sk-test', base_url='https://example.test')
    responses.post('https://example.test/files/upload/', body=body, status=202, content_type='application/json')
    with pytest.raises(UploadError) as caught:
        client.upload_async(b'file')
    assert caught.value.idempotency_key == responses.calls[0].request.headers['Idempotency-Key']


def test_image_validation_happens_before_upload():
    client = TeleStoreClient(api_key='sk-test')
    with patch('telestore.client.detect_mime_type', return_value='application/pdf'), patch.object(client, 'upload') as upload:
        with pytest.raises(UploadError):
            client.upload_image(b'pdf', filename='a.pdf')
        upload.assert_not_called()


def test_interrupted_download_preserves_existing_destination(tmp_path):
    client = TeleStoreClient(api_key='sk-test')
    dest = tmp_path / 'existing.txt'
    dest.write_bytes(b'original')
    response = Mock(status_code=200)
    response.iter_content.side_effect = requests.ConnectionError('interrupted')
    with patch.object(client._session, 'get', return_value=response):
        with pytest.raises(DownloadError):
            client.download('file', dest)
    assert dest.read_bytes() == b'original'
    assert list(tmp_path.iterdir()) == [dest]
    response.close.assert_called_once()


def test_resumable_download_requests_only_missing_bytes(tmp_path):
    client = TeleStoreClient(api_key='sk-test', base_url='https://example.test')
    destination = tmp_path / 'large.bin'
    partial = _partial_path(destination, client.get_url('file', 'download'))
    partial.write_bytes(b'abc')
    response = Mock(status_code=206)
    response.headers = {
        'ETag': etag(b'abcdef'),
        'Content-Range': 'bytes 3-5/6',
        'Content-Length': '3',
    }
    response.iter_content.return_value = [b'd', b'ef']

    with patch.object(client._session, 'get', return_value=response) as get:
        result = client.download('file', destination, resume=True)

    assert result == destination
    assert destination.read_bytes() == b'abcdef'
    assert not partial.exists()
    get.assert_called_once_with(
        'https://example.test/files/download/file/',
        headers={'Range': 'bytes=3-'},
        stream=True,
        timeout=client.timeout,
    )


def test_interrupted_resumable_download_retains_partial_bytes(tmp_path):
    client = TeleStoreClient(api_key='sk-test')
    destination = tmp_path / 'large.bin'
    partial = _partial_path(destination, client.get_url('file', 'download'))
    partial.write_bytes(b'abc')
    response = Mock(status_code=206)
    response.headers = {'ETag': etag(b'abcdefghi'), 'Content-Range': 'bytes 3-8/9', 'Content-Length': '6'}
    response.iter_content.side_effect = requests.ConnectionError('interrupted')

    with patch.object(client._session, 'get', return_value=response):
        with pytest.raises(DownloadError):
            client.download('file', destination, resume=True)

    assert partial.read_bytes() == b'abc'
    assert not destination.exists()


def test_resume_restarts_safely_when_server_ignores_range(tmp_path):
    client = TeleStoreClient(api_key='sk-test')
    destination = tmp_path / 'large.bin'
    partial = _partial_path(destination, client.get_url('file', 'download'))
    partial.write_bytes(b'old-partial')
    response = Mock(status_code=200)
    response.headers = {'Content-Length': '3'}
    response.iter_content.return_value = [b'new']

    with patch.object(client._session, 'get', return_value=response):
        client.download('file', destination, resume=True)

    assert destination.read_bytes() == b'new'
    assert not partial.exists()


def test_resume_finalizes_complete_partial_file_after_416(tmp_path):
    client = TeleStoreClient(api_key='sk-test')
    destination = tmp_path / 'large.bin'
    partial = _partial_path(destination, client.get_url('file', 'download'))
    partial.write_bytes(b'complete')
    response = Mock(status_code=416, ok=False)
    response.headers = {'ETag': etag(b'complete'), 'Content-Range': 'bytes */8'}

    with patch.object(client._session, 'get', return_value=response):
        result = client.download('file', destination, resume=True)

    assert result == destination
    assert destination.read_bytes() == b'complete'
    assert not partial.exists()


def etag(data):
    return '"sha256-' + hashlib.sha256(data).hexdigest() + '"'


def test_corrupt_complete_partial_cannot_replace_destination(tmp_path):
    client = TeleStoreClient(api_key='test')
    destination = tmp_path / 'output'
    destination.write_bytes(b'original')
    partial = _partial_path(destination, client.get_url('file', 'download'))
    partial.write_bytes(b'wrong')
    response = Mock(status_code=416, headers={'Content-Range': 'bytes */5', 'ETag': etag(b'right')})
    with patch.object(client._session, 'get', return_value=response), pytest.raises(DownloadError):
        client.download('file', destination, resume=True)
    assert destination.read_bytes() == b'original'
    assert not partial.exists()
    assert partial != _partial_path(destination, client.get_url('another', 'download'))


def test_resume_without_validator_restarts_in_full(tmp_path):
    client = TeleStoreClient(api_key='test')
    dest = tmp_path / 'file'
    _partial_path(dest, client.get_url('id', 'download')).write_bytes(b'old')
    ranged = Mock(status_code=206, headers={'Content-Range': 'bytes 3-4/5'})
    full = Mock(status_code=200, headers={'Content-Length': '5'})
    full.iter_content.return_value = [b'fresh']
    with patch.object(client._session, 'get', side_effect=[ranged, full]) as get:
        client.download('id', dest, resume=True)
    assert 'headers' not in get.call_args.kwargs
    assert dest.read_bytes() == b'fresh'


@responses.activate
def test_api_session_rejects_cross_origin_redirects():
    from telestore.exceptions import DownloadError
    responses.get('https://example.test/files/download/f/', status=302, headers={'Location': 'https://other.test/f'})
    with TeleStoreClient('test', base_url='https://example.test') as client, pytest.raises(DownloadError):
        client.download('f')
    assert len(responses.calls) == 1


def test_transport_failure_returns_accepted_handle():
    with TeleStoreClient('test') as client, patch.object(client._session, 'get', side_effect=requests.ConnectionError()):
        with pytest.raises(UploadError) as caught:
            client.wait_for_upload('known')
        assert caught.value.task_id == 'known'


@responses.activate
def test_file_listing_uses_continuation_cursor():
    url = 'https://example.test/files/list/'
    responses.get(url, json={'files': [{'file_id': 'a'}], 'next_cursor': 'next'})
    responses.get(url, json={'files': [{'file_id': 'b'}], 'next_cursor': None})
    with TeleStoreClient('test', base_url='https://example.test') as client:
        assert client.list_file_ids() == ['a', 'b']
    assert 'cursor=next' in responses.calls[1].request.url
