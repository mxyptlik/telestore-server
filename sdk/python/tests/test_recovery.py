import responses
from telestore import TeleStoreClient


@responses.activate
def test_recovery_methods_use_authenticated_owner_endpoints():
    root = 'https://example.test'
    responses.get(root + '/files/trash/?after=12', json={'files': [], 'next_cursor': None})
    responses.post(root + '/files/restore/file-1/', json={'status': 'success', 'file_id': 'file-1', 'is_public': False})
    responses.get(root + '/files/replicas/file-1/', json={'replicas': [{'id': 5, 'status': 'verified'}]})
    responses.delete(root + '/files/replicas/file-1/5/', json={'status': 'success'})
    responses.delete(root + '/files/purge/file-1/', json={'status': 'success'})
    with TeleStoreClient('sk-recovery', base_url=root) as client:
        assert client.list_trash(after=12)['files'] == []
        assert client.restore('file-1')['is_public'] is False
        assert client.list_replicas('file-1')['replicas'][0]['id'] == 5
        assert client.delete_replica('file-1', 5)['status'] == 'success'
        assert client.permanently_delete('file-1')['status'] == 'success'
    assert all(call.request.headers['x-api-key'] == 'sk-recovery' for call in responses.calls)
