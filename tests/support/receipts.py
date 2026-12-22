"""A resumable-receipt harness shared by the Stage 1 evaluation tests.

``ReceiptHarness`` sets up an isolated user, channel and receipt directory, sends
requests through the real Django views, and checks the chunk invariants of the
ledger (docs/evaluation/ledger/chunks.yaml) against the database row and the
bytes on disk. Use it from a Django ``TestCase``::

    harness = ReceiptHarness(self)            # in setUp
    upload_id = harness.create(DATA)
    harness.chunk(upload_id, 4, DATA[4:8])
    harness.assert_invariants(upload_id, DATA)
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.test import Client

from core.models import DiningRoom, DiningRoomMember, ResumableUpload, TelegramChannel, UploadJob, User
from files import parallel_chunks

SESSION_ROOT = '/files/upload/resumable/'


class ReceiptHarness:
    def __init__(self, case, *, chunk_max=4, max_parallel=3, username='eval-receipts'):
        self.case = case
        self.incoming = TemporaryDirectory()
        self.staging = TemporaryDirectory()
        case.addCleanup(self.incoming.cleanup)
        case.addCleanup(self.staging.cleanup)
        config = case.settings(UPLOAD_RESUMABLE_DIR=self.incoming.name, UPLOAD_STAGING_DIR=self.staging.name,
                               UPLOAD_RESUMABLE_CHUNK_MAX_BYTES=chunk_max, UPLOAD_DISK_MIN_FREE_BYTES=1,
                               UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS=max_parallel,
                               UPLOAD_RESUMABLE_PARALLEL_ENABLED=True)
        config.enable()
        case.addCleanup(config.disable)
        # Accepted jobs stay queued: these tests stop at the receipt/staging boundary.
        publisher = patch('files.views.publish_outbox_entry', return_value=None)
        publisher.start()
        case.addCleanup(publisher.stop)
        self.chunk_max = chunk_max
        self.user = User.objects.create_user(username=username)
        channel = TelegramChannel.objects.create(name=f'{username}-channel', chat_id='-1005550001')
        room = DiningRoom.objects.create(name=f'{username}-room', current_channel=channel)
        DiningRoomMember.objects.create(user=self.user, dining_room=room)
        self.client = Client()
        self.client.force_login(self.user)
        self.clock_offset = 0.0

    # -- requests ---------------------------------------------------------
    def create(self, data, *, parallel=True):
        body = {'filename': 'eval.bin', 'size_bytes': len(data), 'mime_type': 'application/octet-stream'}
        if parallel is not None:
            body['parallel'] = parallel
        response = self.client.post(SESSION_ROOT, json.dumps(body), content_type='application/json')
        self.case.assertEqual(response.status_code, 201, response.content)
        return response.json()['upload_id']

    def chunk(self, upload_id, offset, data):
        return self.client.patch(SESSION_ROOT + upload_id + '/', data=data,
                                 content_type='application/offset+octet-stream', HTTP_UPLOAD_OFFSET=str(offset))

    def complete(self, upload_id, digest=None):
        if digest is None:
            return self.client.post(SESSION_ROOT + upload_id + '/complete/')
        return self.client.post(SESSION_ROOT + upload_id + '/complete/', json.dumps({'sha256': digest}),
                                content_type='application/json')

    def status(self, upload_id):
        return self.client.get(SESSION_ROOT + upload_id + '/')

    # -- time -------------------------------------------------------------
    @contextmanager
    def later(self, seconds=None):
        """Run the block as if ``seconds`` (default: one chunk lease) have passed."""
        lease = settings.UPLOAD_RESUMABLE_CHUNK_LEASE_SECONDS
        offset = (lease + 1) if seconds is None else seconds
        real = time.time
        with patch.object(parallel_chunks.time, 'time', lambda: real() + offset):
            yield

    # -- a persistent client ------------------------------------------------
    def finish(self, upload_id, data, *, digest=True, rounds=6):
        """Behave like a well-behaved client after a restart: resend what is
        missing (waiting out stale leases), then finalize. Returns the last
        finalize response."""
        expected = hashlib.sha256(data).hexdigest() if digest else None
        last = None
        for _ in range(rounds):
            receipt = self.status(upload_id).json()
            if receipt.get('job_id'):
                return self.complete(upload_id, expected)
            ranges = receipt.get('received_ranges')
            if ranges is None:  # sequential receipt
                missing = [[receipt['offset'], len(data)]] if receipt['offset'] < len(data) else []
            else:
                missing = parallel_chunks.missing_ranges(ranges, len(data))
            with self.later():
                for start, end in missing:
                    for offset in range(start, end, self.chunk_max):
                        stop = min(end, offset + self.chunk_max)
                        self.chunk(upload_id, offset, data[offset:stop])
                last = self.complete(upload_id, expected)
            if last.status_code == 202:
                return last
        return last

    # -- invariants -----------------------------------------------------------
    def receipt(self, upload_id):
        return ResumableUpload.objects.select_related('upload_job').get(pk=upload_id)

    def assert_invariants(self, upload_id, data, *, max_parallel=None):
        """INV-CHK-001..004/007 and INV-UPL-001/002/004 for one receipt."""
        case = self.case
        upload = self.receipt(upload_id)
        size = upload.expected_size_bytes
        case.assertEqual(size, len(data))
        jobs = UploadJob.objects.filter(user=upload.user, idempotency_key=f'resumable:{upload.pk}')
        case.assertLessEqual(jobs.count(), 1, 'INV-CHK-007: one receipt produced several jobs')
        if upload.chunk_mode == ResumableUpload.MODE_PARALLEL:
            ranges = upload.received_ranges or []
            case.assertEqual(ranges, parallel_chunks.normalize_ranges(ranges), 'INV-CHK-004: ranges not merged')
            case.assertTrue(all(0 <= s < e <= size for s, e in ranges), 'INV-CHK-004: range outside the file')
            if not upload.upload_job_id:
                case.assertEqual(upload.received_size_bytes, parallel_chunks.contiguous_prefix(ranges),
                                 'INV-CHK-004: offset is not the contiguous prefix')
            limit = max_parallel or settings.UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS
            case.assertLessEqual(len(upload.inflight_ranges or []), limit, 'INV-CHK-006')
            if (upload.status == ResumableUpload.STATUS_RECEIVING and upload.receipt_path
                    and os.path.exists(upload.receipt_path)):
                with open(upload.receipt_path, 'rb') as handle:
                    on_disk = handle.read()
                for start, end in ranges:
                    case.assertEqual(on_disk[start:end], data[start:end],
                                     f'INV-CHK-001/003: recorded bytes [{start}, {end}) differ from the client bytes')
        if upload.upload_job_id:
            case.assertEqual(upload.status, ResumableUpload.STATUS_COMPLETED, 'INV-CHK-007')
            job = upload.upload_job
            case.assertEqual(jobs.get().pk, job.pk, 'INV-CHK-007: linked job is not the receipt job')
            staged = job.staged_object
            case.assertEqual(staged.actual_size_bytes, len(data), 'INV-CHK-002: incomplete bytes accepted')
            case.assertEqual(staged.sha256, hashlib.sha256(data).hexdigest(), 'INV-UPL-001: wrong bytes accepted')
            with open(job.staged_path, 'rb') as handle:
                case.assertEqual(handle.read(), data, 'INV-UPL-001: staged bytes differ from the client bytes')
        else:
            case.assertNotEqual(upload.status, ResumableUpload.STATUS_COMPLETED,
                                'INV-UPL-004: completed without a job')
        return upload
