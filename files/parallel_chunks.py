"""Out-of-order, concurrent chunk receipt for parallel resumable uploads.

A parallel receipt stores the byte ranges that are durably written (fsynced)
to its receipt file as merged ``[start, end)`` pairs in ``received_ranges``.
Each chunk request:

1. reserves its range (compare-and-swap on ``range_version``) so no two
   requests can ever write overlapping bytes at the same time;
2. writes and fsyncs its bytes at their offset without holding any lock;
3. commits the range (compare-and-swap again) and drops its reservation.

The database never claims a range whose bytes are not on disk, a retried
chunk that is already recorded is acknowledged without rewriting, and a chunk
that partially overlaps recorded bytes is rejected. Compare-and-swap rather
than row locks keeps this correct on SQLite as well as PostgreSQL.

Sequential (legacy) receipts never enter this module.
"""
from __future__ import annotations

import os
import random
import shutil
import time
import uuid
from dataclasses import dataclass

from django.conf import settings
from django.db import OperationalError
from django.utils import timezone

from core.models import ResumableUpload

CAS_ATTEMPTS = 200


class ChunkContention(Exception):
    """The receipt changed too often to record this chunk; the client may retry."""


# ---------------------------------------------------------------------------
# Pure range helpers (sorted, merged, half-open [start, end) integer pairs)
# ---------------------------------------------------------------------------

def normalize_ranges(ranges):
    """Return sorted, merged, validated ranges; drop anything malformed."""
    cleaned = []
    for item in ranges or []:
        try:
            start, end = int(item[0]), int(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if 0 <= start < end:
            cleaned.append([start, end])
    cleaned.sort()
    merged = []
    for start, end in cleaned:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def merge_range(ranges, start, end):
    return normalize_ranges([*(ranges or []), [start, end]])


def covers(ranges, start, end):
    """True when [start, end) is entirely inside one recorded range."""
    return any(s <= start and end <= e for s, e in normalize_ranges(ranges))


def overlaps(ranges, start, end):
    return any(s < end and start < e for s, e in ranges or [])


def contiguous_prefix(ranges):
    merged = normalize_ranges(ranges)
    return merged[0][1] if merged and merged[0][0] == 0 else 0


def total_bytes(ranges):
    return sum(e - s for s, e in normalize_ranges(ranges))


def missing_ranges(ranges, size):
    missing, cursor = [], 0
    for start, end in normalize_ranges(ranges):
        if start > cursor:
            missing.append([cursor, min(start, size)])
        cursor = max(cursor, end)
    if cursor < size:
        missing.append([cursor, size])
    return [r for r in missing if r[0] < r[1]]


def clip_ranges(ranges, limit):
    return normalize_ranges([[s, min(e, limit)] for s, e in normalize_ranges(ranges) if s < limit])


def live_reservations(inflight, now_ts):
    return [item for item in inflight or [] if len(item) == 4 and float(item[3]) > now_ts]


# ---------------------------------------------------------------------------
# Durable state transitions
# ---------------------------------------------------------------------------

@dataclass
class Reservation:
    outcome: str  # reserved | duplicate | conflict | busy | closed | missing
    upload: ResumableUpload | None
    token: str = ''


def _receiving(upload, now):
    return (upload.status == ResumableUpload.STATUS_RECEIVING and not upload.upload_job_id
            and upload.expires_at > now)


def _read(receipts, upload_pk):
    try:
        return receipts.filter(pk=upload_pk).first(), True
    except OperationalError:
        # SQLite reports concurrent writers as "locked"; treat it as contention.
        return None, False


def _swap(receipts, upload, **changes):
    """Apply changes only if nobody else changed ranges or state since we read."""
    changes['range_version'] = upload.range_version + 1
    changes['updated_at'] = timezone.now()
    try:
        updated = receipts.filter(
            pk=upload.pk, range_version=upload.range_version,
            status=ResumableUpload.STATUS_RECEIVING, upload_job__isnull=True,
        ).update(**changes)
    except OperationalError:
        return False
    if updated:
        for name, value in changes.items():
            setattr(upload, name, value)
    return bool(updated)


def _backoff(attempt):
    time.sleep(min(0.05, 0.002 * (attempt + 1)) * random.uniform(0.5, 1.5))  # noqa: S311


def reserve(receipts, upload_pk, start, end, *, max_parallel):
    """Reserve [start, end) for writing, or report why the chunk must not be written."""
    lease = getattr(settings, 'UPLOAD_RESUMABLE_CHUNK_LEASE_SECONDS', 120)
    for attempt in range(CAS_ATTEMPTS):
        upload, ok = _read(receipts, upload_pk)
        if not ok:
            _backoff(attempt)
            continue
        if upload is None:
            return Reservation('missing', None)
        now = timezone.now()
        if not _receiving(upload, now):
            return Reservation('closed', upload)
        received = normalize_ranges(upload.received_ranges)
        if covers(received, start, end):
            return Reservation('duplicate', upload)
        if overlaps(received, start, end):
            return Reservation('conflict', upload)
        now_ts = time.time()
        inflight = live_reservations(upload.inflight_ranges, now_ts)
        if overlaps([[s, e] for s, e, _token, _expiry in inflight], start, end):
            return Reservation('in_flight', upload)
        if len(inflight) >= max_parallel:
            return Reservation('busy', upload)
        token = uuid.uuid4().hex
        if _swap(receipts, upload, inflight_ranges=[*inflight, [start, end, token, now_ts + lease]]):
            return Reservation('reserved', upload, token)
        _backoff(attempt)
    raise ChunkContention


def release(receipts, upload_pk, token):
    """Drop a reservation after a failed write; harmless if it already expired."""
    for attempt in range(CAS_ATTEMPTS):
        upload, ok = _read(receipts, upload_pk)
        if not ok:
            _backoff(attempt)
            continue
        if upload is None or not any(item[2] == token for item in upload.inflight_ranges or []):
            return
        remaining = [item for item in upload.inflight_ranges if item[2] != token]
        if _swap(receipts, upload, inflight_ranges=remaining):
            return
        if upload.status != ResumableUpload.STATUS_RECEIVING or upload.upload_job_id:
            return
        _backoff(attempt)
    # Give up quietly: the reservation lease expires on its own.


def commit(receipts, upload_pk, token, start, end):
    """Record durably written bytes. Returns the updated receipt or None if the
    reservation was invalidated (receipt reset, expired or finalized)."""
    for attempt in range(CAS_ATTEMPTS):
        upload, ok = _read(receipts, upload_pk)
        if not ok:
            _backoff(attempt)
            continue
        if upload is None or not any(item[2] == token for item in upload.inflight_ranges or []):
            return None
        received = merge_range(upload.received_ranges, start, end)
        remaining = [item for item in upload.inflight_ranges if item[2] != token]
        if _swap(receipts, upload, received_ranges=received, inflight_ranges=remaining,
                 received_size_bytes=contiguous_prefix(received)):
            return upload
        if upload.status != ResumableUpload.STATUS_RECEIVING or upload.upload_job_id:
            return None
        _backoff(attempt)
    raise ChunkContention


def has_room(path, size):
    directory = os.path.dirname(path) or '.'
    return shutil.disk_usage(directory).free - size >= settings.UPLOAD_DISK_MIN_FREE_BYTES


def write_at(path, offset, data):
    """Write bytes at an absolute offset and make them durable before commit."""
    with open(path, 'r+b') as target:
        target.seek(offset)
        target.write(data)
        target.flush()
        os.fsync(target.fileno())
