"""Production checks of the Stage 2 ledger rules against real data (layer L9).

Each check returns a list of violations (small dicts with identifiers only).
``run_checks(alert=True)`` raises a deduplicated critical OperationalAlert per
failing check (delivered to Telegram by the existing alert task). Run by the
periodic task ``files.tasks.check_part_invariants_task`` and the management
command ``check_part_invariants``.
"""
from __future__ import annotations

import os
from datetime import timedelta

from django.conf import settings
from django.db.models import Count, Exists, F, OuterRef, Q, Sum
from django.utils import timezone

from core.models import PartOrphan, ResumableUpload, StoredFile, StoredFilePart

from . import config, pipeline
from .layout import LayoutError, check_tiling

LIMIT = 100


def ready_files_have_all_parts():
    """INV-PRT-001: every live/trashed file has part_count stored parts summing to its size."""
    files = (StoredFile.all_objects.filter(purged_at__isnull=True)
             .annotate(parts_total=Count('parts'),
                       parts_stored=Count('parts', filter=Q(parts__state=StoredFilePart.STATE_STORED)),
                       parts_bytes=Sum('parts__size'))
             .filter(~Q(parts_total=F('part_count')) | ~Q(parts_stored=F('part_count'))
                     | ~Q(parts_bytes=F('size_bytes'))))
    violations = [{'file': pk} for pk in files.values_list('pk', flat=True)[:LIMIT]]
    missing_digest = StoredFile.all_objects.filter(purged_at__isnull=True, part_count__gt=1, content_sha256='')
    violations += [{'file': pk, 'reason': 'no_sha256'} for pk in missing_digest.values_list('pk', flat=True)[:LIMIT]]
    return violations


def part_ranges_tile_file():
    """INV-PRT-002 / 005: the parts of each multi-part file tile [0, size) in order."""
    violations = []
    for file in StoredFile.all_objects.filter(purged_at__isnull=True, part_count__gt=1).iterator(chunk_size=200):
        parts = list(StoredFilePart.objects.filter(file=file).order_by('index').only('index', 'offset', 'size'))
        try:
            check_tiling(parts, file.size_bytes)
        except LayoutError:
            violations.append({'file': file.pk})
        if len(violations) >= LIMIT:
            break
    return violations


def stored_parts_have_hash_and_location():
    """INV-PRT-003 support: every stored part of a multi-part file has a sha256 and a message."""
    parts = StoredFilePart.objects.filter(state=StoredFilePart.STATE_STORED).filter(
        Q(file__part_count__gt=1) | Q(file__isnull=True)).filter(
        Q(sha256='') | Q(message_id__isnull=True) | Q(channel__isnull=True))
    return [{'part': pk} for pk in parts.values_list('pk', flat=True)[:LIMIT]]


def orphan_part_messages(*, older_than=timedelta(hours=1)):
    """INV-PRT-004 support: deletion-queue entries not resolved in time, and messages of
    ended uploads that were never queued."""
    cutoff = timezone.now() - older_than
    stuck = PartOrphan.objects.filter(resolved_at__isnull=True, created_at__lte=cutoff)
    violations = [{'orphan': pk} for pk in stuck.values_list('pk', flat=True)[:LIMIT]]
    unqueued = (StoredFilePart.objects.filter(file__isnull=True, message_id__isnull=False,
                                              upload__status__in=pipeline.ENDED, updated_at__lte=cutoff)
                .exclude(Exists(PartOrphan.objects.filter(channel_id=OuterRef('channel_id'),
                                                          message_id=OuterRef('message_id')))))
    violations += [{'part': pk, 'reason': 'not_queued'} for pk in unqueued.values_list('pk', flat=True)[:LIMIT]]
    return violations


def stale_part_staging():
    """INV-PRT-007 support: leases far past expiry, and staging bytes that outlived their upload."""
    now = timezone.now()
    grace = timedelta(seconds=config.lease_seconds())
    stale = StoredFilePart.objects.filter(state=StoredFilePart.STATE_TRANSFERRING, lease_expires_at__lte=now - grace)
    violations = [{'part': pk, 'reason': 'lease_expired'} for pk in stale.values_list('pk', flat=True)[:LIMIT]]
    leftovers = ResumableUpload.objects.filter(
        chunk_mode=ResumableUpload.MODE_SPLIT, updated_at__lte=now - grace,
        status__in=[ResumableUpload.STATUS_COMPLETED, *pipeline.ENDED]).exclude(receipt_path='')
    violations += [{'upload': str(pk), 'reason': 'staging_left'} for pk in leftovers.values_list('pk', flat=True)[:LIMIT]]
    return violations


def uploads_within_window():
    """INV-PRT-006: no active split upload has more than W part files on disk."""
    violations = []
    for upload in ResumableUpload.objects.filter(chunk_mode=ResumableUpload.MODE_SPLIT,
                                                 status__in=pipeline.ACTIVE).exclude(receipt_path='')[:1000]:
        try:
            on_disk = [name for name in os.listdir(upload.receipt_path) if name.startswith('p')]
        except FileNotFoundError:
            continue
        if len(on_disk) > (upload.part_window or 1):
            violations.append({'upload': str(upload.pk), 'parts_on_disk': len(on_disk)})
    return violations


def single_part_mirrors_file():
    """INV-PRT-008 support: a one-part file's part row matches the file's own location."""
    drift = (StoredFilePart.objects.filter(file__part_count=1, index=0, file__purged_at__isnull=True)
             .filter(~Q(size=F('file__size_bytes')) | ~Q(channel_id=F('file__channel_id'))
                     | ~Q(message_id=F('file__message_id')) & ~Q(file__message_id__isnull=True)))
    return [{'part': pk} for pk in drift.values_list('pk', flat=True)[:LIMIT]]


def stalled_split_uploads(*, older_than=timedelta(hours=6)):
    """INV-PRT-009 support: finalizing uploads that have not finished, and parked parts."""
    cutoff = timezone.now() - older_than
    stalled = ResumableUpload.objects.filter(chunk_mode=ResumableUpload.MODE_SPLIT,
                                             status=ResumableUpload.STATUS_FINALIZING, updated_at__lte=cutoff)
    violations = [{'upload': str(pk)} for pk in stalled.values_list('pk', flat=True)[:LIMIT]]
    parked = StoredFilePart.objects.filter(state=StoredFilePart.STATE_STAGED, attempts__gte=config.max_attempts(),
                                           upload__status__in=pipeline.ACTIVE)
    violations += [{'part': pk, 'reason': 'parked'} for pk in parked.values_list('pk', flat=True)[:LIMIT]]
    return violations


CHECKS = {
    'ready_files_have_all_parts': ('INV-PRT-001', ready_files_have_all_parts),
    'part_ranges_tile_file': ('INV-PRT-002', part_ranges_tile_file),
    'stored_parts_have_hash_and_location': ('INV-PRT-003', stored_parts_have_hash_and_location),
    'orphan_part_messages': ('INV-PRT-004', orphan_part_messages),
    'uploads_within_window': ('INV-PRT-006', uploads_within_window),
    'stale_part_staging': ('INV-PRT-007', stale_part_staging),
    'single_part_mirrors_file': ('INV-PRT-008', single_part_mirrors_file),
    'stalled_split_uploads': ('INV-PRT-009', stalled_split_uploads),
}


def run_checks(*, alert=False, only=None):
    """Run every check; returns {name: {'rule', 'violations'}}."""
    from core.alerts import record_operational_alert
    report = {}
    for name, (rule, check) in CHECKS.items():
        if only and name not in only:
            continue
        violations = check()
        report[name] = {'rule': rule, 'violations': violations}
        if alert and violations:
            record_operational_alert(f'invariant_violation.{name}', severity='critical',
                                     dedupe_key=f'invariant:{name}', detail={'count': len(violations)})
    return report
