"""Check the Python SDK's promises against a TeleStore server you are running.

From TeleStore-next/, with the server, worker and Beat running:

    export TELESTORE_API_KEY='your key'
    python tools/local_sdk_check.py                      # http://127.0.0.1:8020
    python tools/local_sdk_check.py --large-mb 25        # also the big-file route

It uploads small random files of its own, checks them, and moves them to the bin.
It never touches files it did not create.
"""
import argparse
import os
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'sdk' / 'python'))
import requests  # noqa: E402
import telestore  # noqa: E402
from telestore import TeleStoreClient  # noqa: E402

PNG = bytes.fromhex(
    '89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de'
    '0000000c49444154789c63f8cfc0000003010100c9fe92ef0000000049454e44ae426082')


def raises(kind, action):
    try:
        action()
    except kind:
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--base-url', default='http://127.0.0.1:8020')
    parser.add_argument('--large-mb', type=int, default=0, help='also send one file of this size')
    options = parser.parse_args()
    key = os.environ.get('TELESTORE_API_KEY')
    if not key:
        sys.exit('Set TELESTORE_API_KEY first.')

    failures = []
    created = []

    def check(promise, action):
        try:
            passed, note = bool(action()), ''
        except Exception as error:  # report every promise, do not stop at the first
            passed, note = False, f' ({type(error).__name__}: {error})'
        print(f"{'PASS' if passed else 'FAIL'}  {promise}{note}", flush=True)
        if not passed:
            failures.append(promise)

    def keep(uploaded):
        created.append(uploaded.file_id)
        return uploaded

    with TeleStoreClient(api_key=key, base_url=options.base_url) as client, tempfile.TemporaryDirectory() as folder:
        data = os.urandom(200_000)
        first = keep(client.upload(data, filename='sdk-check.bin'))

        def status(url):
            return requests.get(url, timeout=60).status_code

        def to_disk():
            path = client.download(first.file_id, destination=Path(folder) / 'saved.bin', resume=True)
            return Path(path).read_bytes() == data

        def from_path():
            source = Path(folder) / 'from-disk.txt'
            source.write_bytes(b'from disk')
            return client.download(keep(client.upload(source)).file_id) == b'from disk'

        def background():
            job = client.upload_async(b'background', filename='background.txt')
            return client.download(keep(client.wait_for_upload(job['task_id'])).file_id) == b'background'

        def same_request_twice():
            request = str(uuid4())
            one = keep(client.upload_resumable(data, filename='resumable.bin', idempotency_key=request))
            two = client.upload_resumable(data, filename='resumable.bin', idempotency_key=request)
            return one.file_id == two.file_id and client.download(one.file_id) == data

        def private_by_default():
            return status(client.get_url(first.file_id)) in (401, 403)

        def share_then_revoke():
            link = client.share(first.file_id, expires_in_seconds=3600)['share_download_url']
            opened = requests.get(link, timeout=60).content == data
            client.make_private(first.file_id)
            return opened and status(link) in (401, 403, 404)

        def trash_and_restore():
            link = client.share(first.file_id)['share_download_url']
            client.delete(first.file_id)
            hidden = first.file_id not in client.list_file_ids() and status(link) in (401, 403, 404)
            client.restore(first.file_id)
            return hidden and status(link) in (401, 403, 404) and client.download(first.file_id) == data

        def bad_key():
            with TeleStoreClient(api_key='not-a-real-key', base_url=options.base_url) as stranger:
                return raises(telestore.AuthenticationError, stranger.list_files)

        check('bytes come back the same', lambda: client.download(first.file_id) == data)
        check('download straight to a file on disk', to_disk)
        check('upload a file from disk', from_path)
        check('text comes back the same',
              lambda: client.download_text(keep(client.upload_text('héllo', filename='a.txt')).file_id) == 'héllo')
        check('JSON comes back the same',
              lambda: client.download_json(keep(client.upload_json({'n': 1})).file_id) == {'n': 1})
        check('image upload accepts an image', lambda: keep(client.upload_image(PNG, filename='dot.png')).file_id)
        # By name only: without python-magic the SDK trusts the extension (LOCAL_TESTING.md, C4).
        check('image upload refuses a non-image name',
              lambda: raises(telestore.TeleStoreError, lambda: client.upload_image(b'not an image', filename='x.pdf')))
        check('background upload finishes', background)
        check('sending the same request twice makes one file', same_request_twice)
        check('the file is in my list', lambda: first.file_id in client.list_file_ids())
        check('files are private by default', private_by_default)
        check('a share link opens, then stops when revoked', share_then_revoke)
        check('delete hides it and kills the link; restore brings it back private', trash_and_restore)
        check('permanent delete is refused before its time',
              lambda: raises(telestore.TeleStoreError, lambda: client.permanently_delete(first.file_id)))
        check('backup copies can be listed', lambda: isinstance(client.list_replicas(first.file_id), dict))
        check('a wrong key is refused', bad_key)
        check('a missing file gives a clear error',
              lambda: raises(telestore.FileNotFoundError, lambda: client.download('no-such-file')))
        if options.large_mb:
            def large():
                source = Path(folder) / 'large.bin'
                source.write_bytes(os.urandom(options.large_mb * 1024 ** 2))
                stored = keep(client.upload_resumable(source))
                saved = client.download(stored.file_id, destination=Path(folder) / 'large-back.bin')
                return Path(saved).read_bytes() == source.read_bytes()
            check(f'a {options.large_mb} MB file comes back the same', large)

        for file_id in created:
            try:
                client.delete(file_id)
            except telestore.TeleStoreError as error:
                print(f'Could not move {file_id} to the bin: {error}')

    print(f"\n{'ALL PASSED' if not failures else f'{len(failures)} FAILED'}")
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
