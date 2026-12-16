"""Execute the shipped guide against the real SDK with an offline HTTP boundary.

No DNS, Telegram, credentials, or real deployment is used. This checks example
compatibility and cleanup intent, not the deployed server or provider behavior.
"""
from pathlib import Path
from unittest.mock import patch
import importlib.util
import json
import os
import sys
import requests

PACKET = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKET.parents[2] / 'sdk/python'))
from telestore import TeleStoreClient

spec = importlib.util.spec_from_file_location('guide_example', PACKET / 'examples/private_lifecycle.py')
guide = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guide)


def response(payload, status=200):
    item = requests.Response()
    item.status_code = status
    item._content = json.dumps(payload).encode()
    item._content_consumed = True
    item.headers['Content-Type'] = 'application/json'
    return item


for fail_share in (False, True):
    calls = []

    def offline_send(session, request, **kwargs):
        calls.append((request.method, request.url, request.body))
        assert request.url.startswith('https://example.invalid/'), request.url
        assert request.headers['x-api-key'] == 'offline-example-key'
        if request.url.endswith('/files/upload/'):
            return response({'file_id': 'offline-file', 'view_url': 'https://example.invalid/private',
                             'download_url': 'https://example.invalid/download'}, 201)
        if request.url.endswith('/files/download/offline-file/'):
            return response({'example': True})
        if request.url.endswith('/files/share/offline-file/'):
            payload = json.loads(request.body)
            if payload['is_public'] and fail_share:
                return response({'error': 'offline simulated failure'}, 503)
            return response({'share_download_url': 'https://example.invalid/signed'})
        raise AssertionError('Unexpected endpoint')

    with patch.dict(os.environ, {'TELESTORE_API_KEY': 'offline-example-key',
                                 'TELESTORE_BASE_URL': 'https://example.invalid'}), \
            patch.object(requests.Session, 'send', offline_send):
        try:
            guide.main()
        except Exception:
            if not fail_share:
                raise
        assert len(calls) == 4
        assert json.loads(calls[-1][2]) == {'is_public': False}

print('PASS: real SDK round trip and share cleanup intent, including failed sharing; offline HTTP only.')
