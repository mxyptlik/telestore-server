"""L6: published SDK versions keep working against today's server (INV-CMP-001, INV-CHK-005).

Replays the committed transcripts in tests/support/transcripts/ (see
tests/support/sdk_transcripts.py). To re-record from a released SDK's source:

    TELESTORE_RECORD_SDK=<dir with telestore/__init__.py> TELESTORE_RECORD_VERSION=0.2.3 \\
        python -m pytest tests/evaluation/test_sdk_transcripts.py -k record

Re-record only to add a new released version or new flows: a transcript is
evidence of what an old client did, so it must never be edited to make a
failing replay pass.
"""
import json
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.db import transaction
from django.test import Client, TestCase

from core.models import APIKey, Bot, DiningRoom, DiningRoomMember, TelegramChannel, User
from tests.support.fake_telegram import FakeTelegram
from tests.support.sdk_transcripts import BASE_URL, TRANSCRIPTS, DjangoAdapter, Recorder, load_sdk, replay_flow

SMALL = b'small upload from an old SDK\n' * 4
LARGE = bytes(range(256)) * 2  # 512 bytes, sent in 64-byte resumable chunks
CHUNK = 64


def flow_upload_small(client, workdir):
    client.upload(SMALL, 'small.txt')


def flow_upload_large_resumable(client, workdir):
    client.upload_resumable(LARGE, 'large.bin', chunk_size=CHUNK,
                            idempotency_key='5a3c3c39-6f0e-4d39-9a51-1b2c3d4e5f60')


def flow_upload_status(client, workdir):
    pending = client.upload_async(SMALL, 'status.txt', idempotency_key='0f9b1f43-2a68-4c47-8a7e-9d6f2b1c3e4a')
    client.get_upload_status(pending['task_id'])
    client.get_upload_request_status('0f9b1f43-2a68-4c47-8a7e-9d6f2b1c3e4a')


def flow_download(client, workdir):
    uploaded = client.upload(LARGE, 'download.bin')
    assert client.download(uploaded.file_id) == LARGE
    target = Path(workdir) / 'download.bin'
    client.download(uploaded.file_id, target)
    assert target.read_bytes() == LARGE


def flow_list(client, workdir):
    client.upload(SMALL, 'one.txt')
    client.upload(LARGE, 'two.bin')
    assert len(client.list_files()) == 2
    assert len(list(client.iter_files(page_size=1))) == 2
    client.list_file_ids()


def flow_share(client, workdir):
    uploaded = client.upload(SMALL, 'share.txt')
    client.share(uploaded.file_id)
    client.share(uploaded.file_id, expires_in_seconds=3600)
    client.make_private(uploaded.file_id)


def flow_trash(client, workdir):
    uploaded = client.upload(SMALL, 'trash.txt')
    client.delete(uploaded.file_id)
    client.list_trash()
    client.restore(uploaded.file_id)
    assert client.list_file_ids() == [uploaded.file_id]


FLOWS = {name[len('flow_'):]: function for name, function in sorted(globals().items()) if name.startswith('flow_')}
TRANSCRIPT_FILES = sorted(TRANSCRIPTS.glob('sdk-*.json'))


class SdkServerFixture(TestCase):
    def setUp(self):
        cache.clear()
        self.dirs = [TemporaryDirectory() for _ in range(3)]
        for directory in self.dirs:
            self.addCleanup(directory.cleanup)
        config = self.settings(UPLOAD_STAGING_DIR=self.dirs[0].name, UPLOAD_RESUMABLE_DIR=self.dirs[1].name,
                               UPLOAD_RESUMABLE_CHUNK_MAX_BYTES=CHUNK, UPLOAD_DISK_MIN_FREE_BYTES=1,
                               UPLOAD_RETRY_JITTER_RATIO=0)
        config.enable()
        self.addCleanup(config.disable)
        for target in ('core.tasks.start_attempt_heartbeat',):
            patcher = patch(target, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)
        sleep = patch('time.sleep', return_value=None)  # SDK polling
        sleep.start()
        self.addCleanup(sleep.stop)
        self.telegram = FakeTelegram()
        self.telegram.__enter__()
        self.addCleanup(self.telegram.__exit__, None, None, None)
        self.user = User.objects.create_user(username='sdk-transcripts')
        channel = TelegramChannel.objects.create(name='sdk transcripts', chat_id='-1004242')
        room = DiningRoom.objects.create(name='sdk transcripts', current_channel=channel)
        DiningRoomMember.objects.create(user=self.user, dining_room=room)
        Bot.objects.create(name='sdk-bot', username='sdk_bot', token='fake:sdk')
        self.raw_key = APIKey.generate_key()
        APIKey.objects.create(user=self.user, key=self.raw_key)
        self.django = Client()


@pytest.mark.invariant('INV-CMP-001', 'INV-CHK-005')
class ReplayTranscriptTests(SdkServerFixture):
    def test_transcripts_exist_for_every_supported_version(self):
        versions = {json.loads(path.read_text(encoding='utf-8'))['sdk_version'] for path in TRANSCRIPT_FILES}
        self.assertTrue({'0.2.2', '0.2.3'} <= versions, versions)

    def test_every_recorded_flow_still_works(self):
        checked = 0
        for path in TRANSCRIPT_FILES:
            transcript = json.loads(path.read_text(encoding='utf-8'))
            for name, steps in sorted(transcript['flows'].items()):
                with self.subTest(sdk=transcript['sdk_version'], flow=name), transaction.atomic():
                    problems = replay_flow(steps, self.django, self, self.raw_key)
                    self.assertEqual(problems, [])
                    checked += len(steps)
                    transaction.set_rollback(True)
        self.assertGreater(checked, 40)

    def test_replay_detects_a_removed_response_field(self):
        """The check has teeth: an old client that read a field the server dropped fails."""
        transcript = json.loads(TRANSCRIPT_FILES[0].read_text(encoding='utf-8'))
        steps = transcript['flows']['upload_small']
        status_step = next(step for step in steps if step['response']['kind'] == 'json')
        status_step['response']['shape']['field_removed_by_a_server_change'] = 'string'
        problems = replay_flow(steps, self.django, self, self.raw_key)
        self.assertTrue(any('field_removed_by_a_server_change: missing' in p for p in problems), problems)


@pytest.mark.skipif(not os.environ.get('TELESTORE_RECORD_SDK'), reason='recording needs an old SDK source dir')
class RecordTranscriptTests(SdkServerFixture):
    def test_record(self):
        version = os.environ['TELESTORE_RECORD_VERSION']
        sdk = load_sdk(Path(os.environ['TELESTORE_RECORD_SDK']), f'telestore_{version.replace(".", "_")}')
        assert sdk.__version__ == version, sdk.__version__
        recorder = Recorder(version, self.raw_key)
        for name, run in FLOWS.items():
            with transaction.atomic(), TemporaryDirectory() as workdir:
                recorder.flow(name)
                client = sdk.TeleStoreClient(self.raw_key, base_url=BASE_URL, poll_interval=0)
                client._session.mount(BASE_URL, DjangoAdapter(self.django, self, self.raw_key, recorder.exchange))
                started = time.monotonic()
                run(client, workdir)
                assert time.monotonic() - started < 60
                transaction.set_rollback(True)
        recorder.save(TRANSCRIPTS / f'sdk-{version}.json')
