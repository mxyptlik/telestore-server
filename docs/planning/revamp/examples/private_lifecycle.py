"""Explicit non-production integration example; creates a file and a brief share.

Uses local environment credentials; never logs them or the bearer-style share URL.
"""
import os
from telestore import TeleStoreClient


def main():
    with TeleStoreClient(
        api_key=os.environ['TELESTORE_API_KEY'],
        base_url=os.environ['TELESTORE_BASE_URL'],
    ) as client:
        stored = client.upload_json({'example': True}, filename='example.json')
        assert client.download_json(stored.file_id) == {'example': True}
        try:
            shared = client.share(stored.file_id, expires_in_seconds=3600)
            assert shared['share_download_url']
            print('Authenticated round trip and explicit share creation confirmed.')
        finally:
            client.make_private(stored.file_id)
        print('File is private again. The created file remains in the account.')


if __name__ == '__main__':
    main()
