"""Shared helpers for the Stage 2 (split upload) tests.

FakeTelegram stands in for files.parts.transport.TelegramPartTransport. It
keeps messages in memory, so tests never touch the real Telegram API, and it
can be told to fail, FloodWait, time out (publishing or not) or lose messages.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections import deque
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import override_settings

from core.models import DiningRoom, DiningRoomMember, TelegramChannel, User
from files.parts import transport as transport_module
from files.parts.transport import (
    FoundMessage, PartFloodWait, PartOutcomeUnknown, PartSendFailed, SentPart, operation_marker,
)

SESSION_ROOT = '/files/upload/resumable/'
PART = 64          # part size used by most tests (bytes)
CHUNK = 16         # chunk size limit used by most tests (bytes)


class FakeTelegram:
    synchronous = True

    def __init__(self):
        self.messages = {}            # (chat_id, message_id) -> {'data', 'caption', 'document_id'}
        self.next_id = 1000
        self.script = deque()         # queued outcomes for upload(): 'ok', 'fail', 'flood', 'unknown', 'unknown_sent', 'short'
        self.uploads = 0
        self.deleted = []
        self.reads = []

    # -- helpers ---------------------------------------------------------
    def _publish(self, chat_id, data, caption):
        self.next_id += 1
        self.messages[(str(chat_id), self.next_id)] = {
            'data': data, 'caption': caption, 'document_id': f'doc{self.next_id}'}
        return self.next_id

    def message_ids(self, chat_id=None):
        return sorted(mid for (chat, mid) in self.messages if chat_id is None or chat == str(chat_id))

    def data(self, chat_id, message_id):
        return self.messages[(str(chat_id), message_id)]['data']

    def lose(self, chat_id, message_id):
        self.messages.pop((str(chat_id), message_id), None)

    # -- transport API ---------------------------------------------------
    def upload(self, path, filename, chat_id, operation_token, *, before_publish=None):
        self.uploads += 1
        outcome = self.script.popleft() if self.script else 'ok'
        with open(path, 'rb') as handle:
            data = handle.read()
        if outcome == 'fail':
            raise PartSendFailed('telegram_failed')
        if outcome == 'flood':
            raise PartFloodWait(3)
        caption = operation_marker(operation_token)
        if outcome == 'unknown':
            raise PartOutcomeUnknown('telegram_timeout')
        if outcome == 'short':
            data = data[:-1]          # Telegram stored fewer bytes than were sent
        message_id = self._publish(chat_id, data, caption)
        if outcome == 'unknown_sent':
            raise PartOutcomeUnknown('telegram_timeout')
        return SentPart(message_id, f'doc{message_id}', f'doc{message_id}', len(data))

    def find(self, chat_id, operation_token, *, limit=200):
        caption = operation_marker(operation_token)
        return [FoundMessage(mid, m['document_id'], m['document_id'], len(m['data']))
                for (chat, mid), m in sorted(self.messages.items())
                if chat == str(chat_id) and m['caption'] == caption]

    def inspect(self, chat_id, message_id):
        message = self.messages.get((str(chat_id), message_id))
        if message is None:
            return None
        return {'size': len(message['data']), 'document_id': message['document_id']}

    def forward(self, message_id, from_chat_id, to_chat_id):
        source = self.messages[(str(from_chat_id), message_id)]
        new_id = self._publish(to_chat_id, source['data'], source['caption'])
        self.messages[(str(to_chat_id), new_id)]['document_id'] = source['document_id']
        return new_id

    def delete(self, chat_id, message_id):
        self.deleted.append((str(chat_id), message_id))
        self.messages.pop((str(chat_id), message_id), None)

    def stream(self, chat_id, message_id, part_size, offset, length):
        message = self.messages.get((str(chat_id), message_id))
        if message is None:
            raise ValueError(f'Message {message_id} not found or has no media')
        if len(message['data']) != part_size:
            raise ValueError('size mismatch')
        self.reads.append((message_id, offset, length))
        data = message['data'][offset:offset + length]
        return iter([data[i:i + 7] for i in range(0, len(data), 7)])


class SplitFixture:
    """Flag on, tiny parts, a temporary staging area and FakeTelegram installed."""

    part_size = PART
    part_window = 2

    def setUp(self):
        super().setUp()
        self.incoming = TemporaryDirectory()
        self.staging = TemporaryDirectory()
        self.addCleanup(self.incoming.cleanup)
        self.addCleanup(self.staging.cleanup)
        config = override_settings(
            UPLOAD_RESUMABLE_DIR=self.incoming.name, UPLOAD_STAGING_DIR=self.staging.name,
            UPLOAD_RESUMABLE_CHUNK_MAX_BYTES=CHUNK, UPLOAD_DISK_MIN_FREE_BYTES=1,
            UPLOAD_PART_SIZE_BYTES=self.part_size, UPLOAD_PART_WINDOW=self.part_window,
            UPLOAD_SPLIT_ALLOW_SLOW_HASH=True, UPLOAD_MAX_FILE_BYTES=50 * 1024 ** 3,
            BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=False, FEATURE_FLAGS={'split_uploads': True})
        config.enable()
        self.addCleanup(config.disable)
        self.telegram = FakeTelegram()
        previous = transport_module.set_transport(self.telegram)
        self.addCleanup(transport_module.set_transport, previous)
        for target in ('files.parts.pipeline.schedule_pump', 'files.parts.pipeline.schedule_transfer'):
            patcher = patch(target, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)
        publisher = patch('files.views.publish_outbox_entry', return_value=None)
        publisher.start()
        self.addCleanup(publisher.stop)
        self.user = User.objects.create_user(username='split-owner', password='unused-test-password')
        self.channel = TelegramChannel.objects.create(name='split parts', chat_id='-100555')
        room = DiningRoom.objects.create(name='split parts', current_channel=self.channel)
        DiningRoomMember.objects.create(user=self.user, dining_room=room)
        self.client.force_login(self.user)

    # -- HTTP helpers ----------------------------------------------------
    def create(self, data, **extra):
        body = {'filename': 'big.bin', 'size_bytes': len(data), 'mime_type': 'application/octet-stream',
                'parallel': True, 'split': True, **extra}
        return self.client.post(SESSION_ROOT, json.dumps(body), content_type='application/json')

    def chunk(self, upload_id, offset, data):
        return self.client.patch(SESSION_ROOT + upload_id + '/', data=data,
                                 content_type='application/offset+octet-stream', HTTP_UPLOAD_OFFSET=str(offset))

    def complete(self, upload_id, data=None):
        if data is None:
            return self.client.post(SESSION_ROOT + upload_id + '/complete/')
        return self.client.post(SESSION_ROOT + upload_id + '/complete/',
                                json.dumps({'sha256': hashlib.sha256(data).hexdigest()}),
                                content_type='application/json')

    def receipt(self, upload_id):
        return self.client.get(SESSION_ROOT + upload_id + '/').json()

    def drive(self, upload_id, rounds=50):
        """Run pumps and part transfers, as the workers would, until nothing changes."""
        from core.models import StoredFilePart
        from files.parts import pipeline
        status = None
        for _ in range(rounds):
            status = pipeline.pump(upload_id, self.telegram, dispatch=False)
            moved = False
            for part_id in StoredFilePart.objects.filter(
                    upload_id=upload_id, state=StoredFilePart.STATE_STAGED).values_list('pk', flat=True):
                moved |= pipeline.transfer_part(part_id, self.telegram) != 'not_claimed'
            if status in ('completed', 'failed', 'expired') or not moved:
                status = pipeline.pump(upload_id, self.telegram, dispatch=False)
                if not moved:
                    break
        return status

    def upload_all(self, data, *, order=None, digest=True):
        """Send every chunk, respecting the window by draining between refusals."""
        created = self.create(data)
        assert created.status_code == 201, created.content
        upload_id = created.json()['upload_id']
        offsets = list(range(0, len(data), CHUNK)) if order is None else list(order)
        pending = deque(offsets)
        stalls = 0
        while pending:
            offset = pending.popleft()
            response = self.chunk(upload_id, offset, data[offset:offset + CHUNK])
            if response.status_code == 429:
                pending.append(offset)
                self.drive(upload_id)
                stalls += 1
                assert stalls < 10 * len(offsets) + 10, 'window never opened'
                continue
            assert response.status_code == 200, response.content
        done = self.complete(upload_id, data if digest else None)
        assert done.status_code == 202, done.content
        return upload_id


def write_bytes(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as handle:
        handle.write(data)
