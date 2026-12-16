import pytest
import responses
from telestore import TeleStoreClient, FeatureDisabledError


@responses.activate
def test_disabled_upload_is_distinguishable_from_authentication_failure():
    responses.post('https://example.test/files/upload/', status=403, json={
        'code': 'feature_disabled', 'feature': 'api_uploads', 'error': 'Disabled',
    })
    with TeleStoreClient('sk-test', base_url='https://example.test') as client:
        with pytest.raises(FeatureDisabledError) as caught:
            client.upload(b'hello', filename='hello.txt')
    assert caught.value.feature == 'api_uploads'
