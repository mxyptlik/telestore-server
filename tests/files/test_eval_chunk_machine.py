"""L4: a Hypothesis state machine for Stage 1 parallel chunks, linked to specs/upload/Chunks.tla.

The machine drives the real code (the resumable views and files/parallel_chunks.py)
and keeps an independent model of what the receipt must look like. Rules use the
TLA+ action names; where the real code performs several model steps in one call,
the rule is named after all of them:

    SendChunk                       one whole HTTP PATCH (Reserve..Commit in one request)
    ReserveRead_ReserveSwap         parallel_chunks.reserve() for a request held open
    Write / WriteFails_Release      parallel_chunks.write_at() / parallel_chunks.release()
    CommitRead_CommitSwap           parallel_chunks.commit()
    ExpireLease                     the clock passes the reservation lease
    Crash                           a crashpoint fires mid-request; held requests vanish
    Finalize                        one HTTP finalize (StartFinalize, FinCheck, Stage, Link)

Before every step the model predicts the response; after every step the
invariants of docs/evaluation/ledger/chunks.yaml are checked against the database
row and the bytes on disk. Clients may send wrong bytes (like HonestClient=FALSE
in the model); finalize always sends the true file's SHA-256 (Digest=TRUE).
The machine respects the model's LeaseOutlivesWrite assumption; finding F-1 in
test_eval_chunk_faults.py shows what happens without it.

Profiles: the default runs 60 examples per CI run; HYPOTHESIS_PROFILE=nightly
runs 2,000 (see tests/support/hypothesis_profiles.py).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from django.db import transaction
from django.test import Client, TestCase
from hypothesis import HealthCheck, settings as hsettings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule, run_state_machine_as_test

from core import crashpoints
from core.models import DiningRoom, DiningRoomMember, ResumableUpload, TelegramChannel, UploadJob, User
from files import parallel_chunks
from tests.support import hypothesis_profiles  # noqa: F401 - registers profiles

SIZE = 10
CHUNK_MAX = 4
MAX_PARALLEL = 2
LEASE = 120
DATA = bytes(range(65, 65 + SIZE))  # the true file
DIGEST = hashlib.sha256(DATA).hexdigest()
ROOT = '/files/upload/resumable/'
CHUNK_POINTS = ('chunk_reserved_before_write', 'chunk_written_before_commit', 'chunk_committed_before_response')
FINALIZE_POINTS = ('finalize_marked_before_staging', 'staging_written_before_job', 'finalize_staged_before_link',
                   'finalize_linked_before_cleanup')

intervals = st.integers(0, SIZE - 1).flatmap(
    lambda start: st.tuples(st.just(start), st.integers(start + 1, min(SIZE, start + CHUNK_MAX))))


@dataclass
class Entry:
    token: str
    start: int
    end: int
    expired: bool = False


@dataclass
class Held:
    """A request the machine holds open between steps (TLA+ req[r])."""
    start: int
    end: int
    data: bytes
    token: str = ''
    pc: str = 'write'  # write -> commit


@dataclass
class Model:
    recorded: dict = field(default_factory=dict)   # unit -> byte the recording request sent (recData)
    disk: dict = field(default_factory=dict)       # unit -> byte in the receipt file
    file_size: int = 0
    inflight: list = field(default_factory=list)   # Entry, in the row (including expired, not yet dropped)
    status: str = 'receiving'
    linked: bool = False
    job_exists: bool = False

    def units(self, start, end):
        return set(range(start, end))

    def live(self):
        return [e for e in self.inflight if not e.expired]


class ChunkMachine(RuleBasedStateMachine):
    counter = 0

    def __init__(self):
        super().__init__()
        # Each example runs in a savepoint that teardown() rolls back, so
        # examples never see each other's rows.
        self._atomic = transaction.atomic()
        self._atomic.__enter__()
        ChunkMachine.counter += 1
        name = f'machine-{ChunkMachine.counter}'
        self.user = User.objects.create_user(username=name)
        channel = TelegramChannel.objects.create(name=name, chat_id=f'-100777{ChunkMachine.counter:06d}')
        room = DiningRoom.objects.create(name=name, current_channel=channel)
        DiningRoomMember.objects.create(user=self.user, dining_room=room)
        self.client = Client()
        self.client.force_login(self.user)
        response = self.client.post(ROOT, json.dumps({'filename': 'm.bin', 'size_bytes': SIZE, 'parallel': True}),
                                    content_type='application/json')
        assert response.status_code == 201, response.content
        self.upload_id = response.json()['upload_id']
        self.receipts = ResumableUpload.objects.filter(user=self.user)
        self.model = Model()
        self.held: list[Held] = []
        self.offset = 0.0
        self.steps = []

    def teardown(self):
        crashpoints.reset()
        transaction.set_rollback(True)
        self._atomic.__exit__(None, None, None)

    # -- helpers -------------------------------------------------------------
    def row(self):
        return ResumableUpload.objects.select_related('upload_job').get(pk=self.upload_id)

    def predict_reserve(self, start, end):
        m = self.model
        units = m.units(start, end)
        if m.status != 'receiving':
            return 'closed'
        if units <= set(m.recorded):
            return 'duplicate'
        if units & set(m.recorded):
            return 'conflict'
        if any(units & m.units(e.start, e.end) for e in m.live()):
            return 'in_flight'
        if len(m.live()) >= MAX_PARALLEL:
            return 'busy'
        return 'reserved'

    def apply_reserved(self, start, end, token):
        m = self.model
        m.inflight = [e for e in m.inflight if not e.expired] + [Entry(token, start, end)]

    def apply_write(self, start, data):
        m = self.model
        for index, byte in enumerate(data):
            m.disk[start + index] = byte
        m.file_size = max(m.file_size, start + len(data))

    def apply_commit(self, token, start, end, data):
        m = self.model
        if m.status != 'receiving' or not any(e.token == token for e in m.inflight):
            return False
        for index in range(start, end):
            m.recorded[index] = data[index - start]
        m.inflight = [e for e in m.inflight if e.token != token]
        return True

    def clock(self):
        real = time.time
        return patch.object(parallel_chunks.time, 'time', lambda: real() + self.offset)

    def patch_chunk(self, start, data):
        with self.clock():
            return self.client.patch(ROOT + self.upload_id + '/', data=data,
                                     content_type='application/offset+octet-stream', HTTP_UPLOAD_OFFSET=str(start))

    # -- rules ---------------------------------------------------------------
    @rule(interval=intervals, wrong=st.booleans())
    def SendChunk(self, interval, wrong):
        start, end = interval
        data = DATA[start:end] if not wrong else bytes(b ^ 0xFF for b in DATA[start:end])
        expected = self.predict_reserve(start, end)
        response = self.patch_chunk(start, data)
        status = {'closed': 409, 'duplicate': 200, 'conflict': 409, 'in_flight': 409, 'busy': 429,
                  'reserved': 200}[expected]
        assert response.status_code == status, (expected, response.status_code, response.content)
        if expected == 'duplicate':
            assert response.json().get('chunk') == 'duplicate'
        if expected == 'reserved':
            token = 'http'
            self.apply_reserved(start, end, token)
            self.apply_write(start, data)
            assert self.apply_commit(token, start, end, data)

    @precondition(lambda self: len(self.held) < MAX_PARALLEL)
    @rule(interval=intervals, wrong=st.booleans())
    def ReserveRead_ReserveSwap(self, interval, wrong):
        start, end = interval
        data = DATA[start:end] if not wrong else bytes(b ^ 0x55 for b in DATA[start:end])
        expected = self.predict_reserve(start, end)
        with self.clock():
            reservation = parallel_chunks.reserve(self.receipts, self.upload_id, start, end, max_parallel=MAX_PARALLEL)
        assert reservation.outcome == expected, (reservation.outcome, expected)
        if expected == 'reserved':
            self.apply_reserved(start, end, reservation.token)
            self.held.append(Held(start, end, data, reservation.token))

    @precondition(lambda self: any(h.pc == 'write' for h in self.held))
    @rule(pick=st.integers(0, 10))
    def Write(self, pick):
        writers = [h for h in self.held if h.pc == 'write']
        held = writers[pick % len(writers)]
        if self.model.linked:
            # Accepted: the receipt bytes are gone, so the view's write fails and releases.
            with pytest.raises(OSError):
                parallel_chunks.write_at(self.row().receipt_path or os.devnull + '-missing', held.start, held.data)
            parallel_chunks.release(self.receipts, self.upload_id, held.token)
            self.held.remove(held)
            return
        parallel_chunks.write_at(self.row().receipt_path, held.start, held.data)
        self.apply_write(held.start, held.data)
        held.pc = 'commit'

    @precondition(lambda self: any(h.pc == 'write' for h in self.held))
    @rule(pick=st.integers(0, 10))
    def WriteFails_Release(self, pick):
        writers = [h for h in self.held if h.pc == 'write']
        held = writers[pick % len(writers)]
        parallel_chunks.release(self.receipts, self.upload_id, held.token)
        if self.model.status == 'receiving':
            self.model.inflight = [e for e in self.model.inflight if e.token != held.token]
        self.held.remove(held)

    @precondition(lambda self: any(h.pc == 'commit' for h in self.held))
    @rule(pick=st.integers(0, 10))
    def CommitRead_CommitSwap(self, pick):
        committers = [h for h in self.held if h.pc == 'commit']
        held = committers[pick % len(committers)]
        committed = parallel_chunks.commit(self.receipts, self.upload_id, held.token, held.start, held.end)
        expected = self.apply_commit(held.token, held.start, held.end, held.data)
        assert (committed is not None) == expected, (committed, expected)
        self.held.remove(held)

    # LeaseOutlivesWrite: never let a lease expire while its writer has not written.
    @precondition(lambda self: not any(h.pc == 'write' for h in self.held))
    @rule()
    def ExpireLease(self):
        self.offset += LEASE + 1
        for entry in self.model.inflight:
            entry.expired = True

    @rule(interval=intervals, point=st.sampled_from(CHUNK_POINTS))
    def Crash(self, interval, point):
        """A whole chunk request whose process dies at a crashpoint; held requests vanish too."""
        start, end = interval
        data = DATA[start:end]
        expected = self.predict_reserve(start, end)
        crashpoints.reset()
        with crashpoints.armed(point):
            try:
                self.patch_chunk(start, data)
                crashed = False
            except crashpoints.SimulatedCrash:
                crashed = True
        crashpoints.reset()
        assert crashed == (expected == 'reserved'), (expected, crashed)
        if crashed:
            token = f'crashed-{len(self.steps)}'
            self.steps.append(point)
            self.apply_reserved(start, end, token)
            if point != 'chunk_reserved_before_write':
                self.apply_write(start, data)
            if point == 'chunk_committed_before_response':
                self.apply_commit(token, start, end, data)
        self.held.clear()  # the restarted server has no open requests

    @rule(crash=st.one_of(st.none(), st.sampled_from(FINALIZE_POINTS)))
    def Finalize(self, crash):
        m = self.model
        complete = set(m.recorded) == set(range(SIZE))
        content = bytes(m.disk.get(i, 0) for i in range(SIZE))
        crashpoints.reset()
        try:
            with crashpoints.armed(crash) if crash else _null():
                response = self.client.post(ROOT + self.upload_id + '/complete/', json.dumps({'sha256': DIGEST}),
                                            content_type='application/json')
        except crashpoints.SimulatedCrash:
            response = None
        finally:
            crashpoints.reset()
        if m.linked or (m.job_exists and m.status != 'completed'):
            # _recover_accepted_resumable_job links an accepted job first.
            assert response is None or response.status_code == 202, response.content
            if response is not None:
                m.linked, m.status = True, 'completed'
            return
        if not complete:
            assert response is not None and response.status_code == 409, response and response.content
            return
        if response is None:  # crashed somewhere inside finalize
            if crash in ('finalize_marked_before_staging', 'staging_written_before_job'):
                m.status, m.inflight = 'finalizing', []
            elif crash == 'finalize_staged_before_link':
                assert content == DATA  # a mismatch is answered before this point
                m.status, m.inflight, m.job_exists = 'finalizing', [], True
            else:
                m.status, m.inflight, m.job_exists, m.linked = 'completed', [], True, True
            return
        if content == DATA:
            assert response.status_code == 202, response.content
            m.status, m.inflight, m.job_exists, m.linked = 'completed', [], True, True
        else:
            assert (response.status_code, response.json().get('code')) == (409, 'checksum_mismatch'), response.content
            m.recorded, m.disk, m.file_size, m.inflight, m.status = {}, {}, 0, [], 'receiving'

    # -- invariants (checked after every step) ----------------------------------------
    @invariant()
    def model_and_code_agree_on_recorded_ranges(self):
        row = self.row()
        if row.upload_job_id:
            return
        recorded = set()
        for start, end in row.received_ranges:
            recorded |= set(range(start, end))
        assert recorded == set(self.model.recorded), (row.received_ranges, sorted(self.model.recorded))
        assert row.status == self.model.status, (row.status, self.model.status)

    @invariant()
    def ranges_well_formed(self):  # INV-CHK-004
        row = self.row()
        ranges = row.received_ranges
        assert ranges == parallel_chunks.normalize_ranges(ranges)
        assert all(0 <= s < e <= SIZE for s, e in ranges)
        if not row.upload_job_id:
            assert row.received_size_bytes == parallel_chunks.contiguous_prefix(ranges)

    @invariant()
    def recorded_bytes_are_client_bytes(self):  # INV-CHK-001, INV-CHK-003
        row = self.row()
        if row.upload_job_id or row.status != 'receiving' or not os.path.exists(row.receipt_path):
            return
        with open(row.receipt_path, 'rb') as handle:
            on_disk = handle.read()
        for index, byte in self.model.recorded.items():
            assert on_disk[index] == byte, f'recorded byte {index} was rewritten'

    @invariant()
    def inflight_bounded(self):  # INV-CHK-006
        assert len(self.row().inflight_ranges) <= MAX_PARALLEL

    @invariant()
    def finalize_only_complete_true_bytes_once(self):  # INV-CHK-002, INV-CHK-007, INV-UPL-001
        row = self.row()
        jobs = UploadJob.objects.filter(user=self.user, idempotency_key=f'resumable:{row.pk}')
        assert jobs.count() <= 1
        if row.upload_job_id:
            assert row.status == ResumableUpload.STATUS_COMPLETED
            job = jobs.get()
            assert job.pk == row.upload_job_id
            assert job.staged_object.sha256 == DIGEST
            with open(job.staged_path, 'rb') as handle:
                assert handle.read() == DATA
        else:
            assert row.status != ResumableUpload.STATUS_COMPLETED


class _null:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


@pytest.mark.invariant('INV-CHK-001', 'INV-CHK-002', 'INV-CHK-003', 'INV-CHK-004', 'INV-CHK-006', 'INV-CHK-007')
@pytest.mark.invariant('INV-UPL-001', 'INV-UPL-004')
class ChunkMachineTests(TestCase):
    def test_chunk_state_machine(self):
        incoming, staging = TemporaryDirectory(), TemporaryDirectory()
        self.addCleanup(incoming.cleanup)
        self.addCleanup(staging.cleanup)
        with self.settings(UPLOAD_RESUMABLE_DIR=incoming.name, UPLOAD_STAGING_DIR=staging.name,
                           UPLOAD_RESUMABLE_CHUNK_MAX_BYTES=CHUNK_MAX, UPLOAD_DISK_MIN_FREE_BYTES=1,
                           UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS=MAX_PARALLEL,
                           UPLOAD_RESUMABLE_CHUNK_LEASE_SECONDS=LEASE,
                           UPLOAD_RESUMABLE_PARALLEL_ENABLED=True), \
                patch('files.views.publish_outbox_entry', return_value=None):
            run_state_machine_as_test(ChunkMachine, settings=hsettings(
                hypothesis_profiles.current(), stateful_step_count=hypothesis_profiles.STEPS,
                suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large], deadline=None))
