"""Production monitors of the Stage 2 ledger rules (INV-PRT-*, layer L9).

They register in the shared registry of ``core/invariant_monitors.py``, which
runs, schedules and alerts for every monitor. Each returns short strings with
identifiers only, for example ``file:12`` or ``part:7 (lease_expired)``, at most
``LIMIT`` per query.
"""
from __future__ import annotations

import os
from datetime import timedelta

from django.db.models import Count, Exists, F, OuterRef, Q, Sum
from django.utils import timezone

from core.invariant_monitors import monitor
from core.models import PartOrphan, ResumableUpload, StoredFile, StoredFilePart
from files.parts import config, pipeline
from files.parts.layout import LayoutError, check_tiling

LIMIT = 100


def _labels(kind, queryset, reason=''):
    suffix = f' ({reason})' if reason else ''
    return [f'{kind}:{pk}{suffix}' for pk in queryset.values_list('pk', flat=True)[:LIMIT]]


@monitor('ready_files_have_all_parts', 'INV-PRT-001')
def ready_files_have_all_parts():
    """Every live/trashed file has part_count stored parts summing to its size."""
    files = (StoredFile.all_objects.filter(purged_at__isnull=True)
             .annotate(parts_total=Count('parts'),
                       parts_stored=Count('parts', filter=Q(parts__state=StoredFilePart.STATE_STORED)),
                       parts_bytes=Sum('parts__size'))
             .filter(~Q(parts_total=F('part_count')) | ~Q(parts_stored=F('part_count'))
                     | ~Q(parts_bytes=F('size_bytes'))))
    violations = _labels('file', files)
    missing_digest = StoredFile.all_objects.filter(purged_at__isnull=True, part_count__gt=1, content_sha256='')
    violations += _labels('file', missing_digest, 'no_sha256')
    return violations


@monitor('part_ranges_tile_file', 'INV-PRT-002', 'INV-PRT-005')
def part_ranges_tile_file():
    """The parts of each multi-part file tile [0, size) in order."""
    violations = []
    for file in StoredFile.all_objects.filter(purged_at__isnull=True, part_count__gt=1).iterator(chunk_size=200):
        parts = list(StoredFilePart.objects.filter(file=file).order_by('index').only('index', 'offset', 'size'))
        try:
            check_tiling(parts, file.size_bytes)
        except LayoutError:
            violations.append(f'file:{file.pk}')
        if len(violations) >= LIMIT:
            break
    return violations


@monitor('stored_parts_have_hash_and_location', 'INV-PRT-003')
def stored_parts_have_hash_and_location():
    """Every stored part of a multi-part file has a sha256 and a message."""
    parts = StoredFilePart.objects.filter(state=StoredFilePart.STATE_STORED).filter(
        Q(file__part_count__gt=1) | Q(file__isnull=True)).filter(
        Q(sha256='') | Q(message_id__isnull=True) | Q(channel__isnull=True))
    return _labels('part', parts)


@monitor('orphan_part_messages', 'INV-PRT-004')
def orphan_part_messages(*, older_than=timedelta(hours=1)):
    """Deletion-queue entries not resolved in time, and messages of
    ended uploads that were never queued."""
    cutoff = timezone.now() - older_than
    stuck = PartOrphan.objects.filter(resolved_at__isnull=True, created_at__lte=cutoff)
    violations = _labels('orphan', stuck)
    unqueued = (StoredFilePart.objects.filter(file__isnull=True, message_id__isnull=False,
                                              upload__status__in=pipeline.ENDED, updated_at__lte=cutoff)
                .exclude(Exists(PartOrphan.objects.filter(channel_id=OuterRef('channel_id'),
                                                          message_id=OuterRef('message_id')))))
    violations += _labels('part', unqueued, 'not_queued')
    return violations


@monitor('stale_part_staging', 'INV-PRT-007')
def stale_part_staging():
    """Leases far past expiry, and staging bytes that outlived their upload."""
    now = timezone.now()
    grace = timedelta(seconds=config.lease_seconds())
    stale = StoredFilePart.objects.filter(state=StoredFilePart.STATE_TRANSFERRING, lease_expires_at__lte=now - grace)
    violations = _labels('part', stale, 'lease_expired')
    leftovers = ResumableUpload.objects.filter(
        chunk_mode=ResumableUpload.MODE_SPLIT, updated_at__lte=now - grace,
        status__in=[ResumableUpload.STATUS_COMPLETED, *pipeline.ENDED]).exclude(receipt_path='')
    violations += _labels('upload', leftovers, 'staging_left')
    return violations


@monitor('uploads_within_window', 'INV-PRT-006')
def uploads_within_window():
    """No active split upload has more than W part files on disk."""
    violations = []
    for upload in ResumableUpload.objects.filter(chunk_mode=ResumableUpload.MODE_SPLIT,
                                                 status__in=pipeline.ACTIVE).exclude(receipt_path='')[:1000]:
        try:
            on_disk = [name for name in os.listdir(upload.receipt_path) if name.startswith('p')]
        except FileNotFoundError:
            continue
        if len(on_disk) > (upload.part_window or 1):
            violations.append(f'upload:{upload.pk} ({len(on_disk)} parts on disk)')
    return violations


@monitor('single_part_mirrors_file', 'INV-PRT-008')
def single_part_mirrors_file():
    """A one-part file's part row matches the file's own location."""
    drift = (StoredFilePart.objects.filter(file__part_count=1, index=0, file__purged_at__isnull=True)
             .filter(~Q(size=F('file__size_bytes')) | ~Q(channel_id=F('file__channel_id'))
                     | ~Q(message_id=F('file__message_id')) & ~Q(file__message_id__isnull=True)))
    return _labels('part', drift)


@monitor('stalled_split_uploads', 'INV-PRT-009')
def stalled_split_uploads(*, older_than=timedelta(hours=6)):
    """Finalizing uploads that have not finished, and parked parts."""
    cutoff = timezone.now() - older_than
    stalled = ResumableUpload.objects.filter(chunk_mode=ResumableUpload.MODE_SPLIT,
                                             status=ResumableUpload.STATUS_FINALIZING, updated_at__lte=cutoff)
    violations = _labels('upload', stalled)
    parked = StoredFilePart.objects.filter(state=StoredFilePart.STATE_STAGED, attempts__gte=config.max_attempts(),
                                           upload__status__in=pipeline.ACTIVE)
    violations += _labels('part', parked, 'parked')
    return violations
