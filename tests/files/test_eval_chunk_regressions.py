"""Regression tests for Stage 1 bugs found by the evaluation tooling (see docs/evaluation/RESULTS.md)."""
import hashlib
from unittest.mock import patch

import pytest
from django.test import TestCase

import files.views
from core.models import ResumableUpload
from tests.support.receipts import ReceiptHarness

DATA = b'0123456789'
WRONG = b'XXXXXXXXXX'


class StaleChecksumResetTests(TestCase):
    """F-2 (found by TLC in specs/upload/Chunks.tla, trace in specs/README.md).

    Two finalize calls for one receipt both pass the completeness check. The
    first finds a checksum mismatch and resets the receipt; the client starts
    re-sending. The second, still staging the old bytes, also finds a mismatch
    and used to reset again, wiping the new round's recorded bytes and live
    reservations (letting two requests write the same bytes at once).
    """

    def setUp(self):
        self.harness = ReceiptHarness(self)

    @pytest.mark.invariant('INV-CHK-003')
    @pytest.mark.invariant('INV-CHK-002')
    def test_a_stale_finalize_does_not_reset_a_newer_upload_round(self):
        harness = self.harness
        upload_id = harness.create(DATA)
        for offset in (0, 4, 8):
            self.assertEqual(harness.chunk(upload_id, offset, WRONG[offset:offset + 4]).status_code, 200)
        digest = hashlib.sha256(DATA).hexdigest()
        real_create = files.views.create_upload_job
        calls = []

        def concurrent_finalize(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                # While this finalize is staging, a second finalize finds the wrong bytes and resets.
                second = harness.complete(upload_id, digest)
                self.assertEqual((second.status_code, second.json()['code']), (409, 'checksum_mismatch'))
                # The client starts again; its next chunk is durably recorded.
                self.assertEqual(harness.chunk(upload_id, 8, DATA[8:]).status_code, 200)
            return real_create(**kwargs)

        with patch('files.views.create_upload_job', side_effect=concurrent_finalize):
            first = harness.complete(upload_id, digest)

        self.assertEqual(first.status_code, 409)
        upload = harness.receipt(upload_id)
        self.assertEqual(upload.status, ResumableUpload.STATUS_RECEIVING)
        self.assertEqual(upload.received_ranges, [[8, 10]], 'the stale finalize wiped the new round')
        harness.assert_invariants(upload_id, DATA)
        # The upload still completes with the right bytes.
        self.assertEqual(harness.finish(upload_id, DATA).status_code, 202)
        harness.assert_invariants(upload_id, DATA)
