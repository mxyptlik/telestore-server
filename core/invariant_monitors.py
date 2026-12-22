"""Production monitors for the Invariant Ledger (Evaluation Philosophy, layer L9).

Each monitor re-checks one ledger rule against real data and returns the ids of
rows (or staged keys) that break it. Monitors only read; the runner records one
deduplicated ``OperationalAlert`` per failing monitor (delivered to Telegram by
the existing alert task). Run them with ``python manage.py check_invariants``;
Celery beat runs them all every INVARIANT_MONITOR_INTERVAL_SECONDS through
``core.tasks.check_invariants_task``.

Any app can add monitors in its own ``<app>/invariant_monitors.py`` (Stage 2:
``files/invariant_monitors.py``); they are loaded at start-up by ``CoreConfig``.
There is one registry, one runner and one alert per failing monitor.

Register a monitor with ``@monitor("<name>", "<rule id>", ...)``; the name is the
``monitor`` field of the ledger rule, and tools/check_invariant_ledger.py finds
registered names by searching for that decorator.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Callable

from django.conf import settings
from django.db.models import Count, F, Q
from django.utils import timezone

from core.models import ResumableUpload, StagedObject, StoredFile, UploadJob

SAMPLE = 20  # ids reported per violation (the alert itself carries no ids)


@dataclass(frozen=True)
class Monitor:
    name: str
    rules: tuple[str, ...]
    check: Callable[[], list[str]]
    doc: str


@dataclass
class MonitorResult:
    name: str
    rules: tuple[str, ...]
    violations: int
    sample: list[str]
    error: str = ''


MONITORS: dict[str, Monitor] = {}


def monitor(name: str, *rules: str):
    def register(check):
        if name in MONITORS and MONITORS[name].check.__module__ != check.__module__:
            raise ValueError(f'invariant monitor {name!r} is registered twice')
        MONITORS[name] = Monitor(name, rules, check, (check.__doc__ or '').strip())
        return check
    return register


def _ids(queryset) -> list[str]:
    return [str(pk) for pk in queryset.values_list('pk', flat=True)]


@monitor('receipt_ranges_well_formed', 'INV-CHK-003', 'INV-CHK-004', 'INV-CHK-006')
def receipt_ranges_well_formed() -> list[str]:
    """Receiving parallel receipts whose ranges are unsorted, overlapping, outside
    the file, disagree with the offset, or hold more reservations than allowed."""
    from files.parallel_chunks import contiguous_prefix, normalize_ranges

    bad = []
    receipts = ResumableUpload.objects.filter(
        chunk_mode=ResumableUpload.MODE_PARALLEL, status=ResumableUpload.STATUS_RECEIVING, upload_job__isnull=True,
    ).only('pk', 'received_ranges', 'inflight_ranges', 'received_size_bytes', 'expected_size_bytes')
    for receipt in receipts.iterator():
        ranges = receipt.received_ranges or []
        if (ranges != normalize_ranges(ranges)
                or any(not (0 <= start < end <= receipt.expected_size_bytes) for start, end in ranges)
                or receipt.received_size_bytes != contiguous_prefix(ranges)
                or len(receipt.inflight_ranges or []) > settings.UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS):
            bad.append(str(receipt.pk))
    return bad


@monitor('completed_receipts_match_job', 'INV-UPL-001', 'INV-CHK-001', 'INV-CHK-002')
def completed_receipts_match_job() -> list[str]:
    """Completed receipts whose job has a different size, or whose job's server
    SHA-256 differs from the digest fixed on the receipt. Only API receipts store
    a digest; for browser receipts the digest is checked at finalize only."""
    receipts = ResumableUpload.objects.filter(status=ResumableUpload.STATUS_COMPLETED, upload_job__isnull=False)
    wrong_size = receipts.exclude(upload_job__size_bytes=F('expected_size_bytes'))
    bad = set(_ids(wrong_size))
    with_digest = receipts.exclude(expected_sha256='').select_related('upload_job').only(
        'pk', 'expected_sha256', 'upload_job__verification_evidence')
    for receipt in with_digest.iterator():
        if receipt.upload_job.verification_evidence.get('server_sha256') != receipt.expected_sha256:
            bad.add(str(receipt.pk))
    return sorted(bad)


@monitor('one_job_per_receipt', 'INV-UPL-002', 'INV-CHK-007')
def one_job_per_receipt() -> list[str]:
    """Receipts linked to a job that does not carry the receipt's own idempotency
    key, and idempotency keys shared by several jobs of one user."""
    bad = []
    linked = ResumableUpload.objects.filter(upload_job__isnull=False).select_related('upload_job').only(
        'pk', 'request_key', 'upload_job__idempotency_key')
    for receipt in linked.iterator():
        # Same identity as files.views._resumable_job_key.
        identity = f'api:{receipt.request_key}' if receipt.request_key else f'resumable:{receipt.pk}'
        if receipt.upload_job.idempotency_key != identity:
            bad.append(f'receipt:{receipt.pk}')
    shared = (UploadJob.objects.exclude(idempotency_key='').values('user_id', 'idempotency_key')
              .annotate(jobs=Count('pk')).filter(jobs__gt=1))
    bad.extend(f"user:{row['user_id']}" for row in shared)
    return bad


@monitor('finalizing_receipts_not_stuck', 'INV-UPL-004', 'INV-CHK-008')
def finalizing_receipts_not_stuck() -> list[str]:
    """Receipts left FINALIZING without a job for longer than
    INVARIANT_FINALIZING_STUCK_SECONDS (default 30 min): a finalize that crashed
    and was never retried. The upload is safe but waits for its client. Split
    uploads never get a job and stay FINALIZING while their parts are sent;
    stalled_split_uploads watches those."""
    limit = getattr(settings, 'INVARIANT_FINALIZING_STUCK_SECONDS', 1800)
    cutoff = timezone.now() - timedelta(seconds=limit)
    return _ids(ResumableUpload.objects.filter(
        status=ResumableUpload.STATUS_FINALIZING, upload_job__isnull=True, updated_at__lt=cutoff,
        expires_at__gt=timezone.now()).exclude(chunk_mode=ResumableUpload.MODE_SPLIT))


@monitor('successful_jobs_have_files', 'INV-UPL-003')
def successful_jobs_have_files() -> list[str]:
    """Successful upload jobs without a stored file, with a stored file of another
    size, or whose stored file has no Telegram message."""
    jobs = UploadJob.objects.filter(status=UploadJob.STATUS_SUCCESS)
    return _ids(jobs.filter(
        Q(stored_file__isnull=True)
        | Q(stored_file__message_id__isnull=True)
        | ~Q(stored_file__size_bytes=F('size_bytes'))))


@monitor('no_purge_before_recovery_deadline', 'INV-DEL-001')
def no_purge_before_recovery_deadline() -> list[str]:
    """Files purged (Telegram messages deleted) that were not trashed, had no
    recovery deadline, or were purged before it."""
    purged = StoredFile.all_objects.filter(purged_at__isnull=False)
    return _ids(purged.filter(
        Q(deleted_at__isnull=True) | Q(recoverable_until__isnull=True) | Q(purged_at__lt=F('recoverable_until'))))


@monitor('trashed_files_have_recovery_deadline', 'INV-DEL-002')
def trashed_files_have_recovery_deadline() -> list[str]:
    """Trashed, unpurged files without a recovery deadline after their deletion."""
    trashed = StoredFile.all_objects.filter(deleted_at__isnull=False, purged_at__isnull=True)
    return _ids(trashed.filter(Q(recoverable_until__isnull=True) | Q(recoverable_until__lte=F('deleted_at'))))


@monitor('staging_orphans', 'INV-UPL-004')
def staging_orphans() -> list[str]:
    """Staged copies in the local staging root that no database row references,
    older than INVARIANT_STAGING_ORPHAN_GRACE_SECONDS (default 1 h). A crash
    between writing the staged copy and committing its job leaves one (F-3)."""
    if getattr(settings, 'UPLOAD_STAGING_BACKEND', 'filesystem') != 'filesystem':
        return []
    root = Path(settings.UPLOAD_STAGING_DIR)
    if not root.is_dir():
        return []
    grace = getattr(settings, 'INVARIANT_STAGING_ORPHAN_GRACE_SECONDS', 3600)
    cutoff = time.time() - grace
    candidates = {path.name: path for path in root.glob('*.ready') if path.is_file() and path.stat().st_mtime < cutoff}
    if not candidates:
        return []
    known = set(StagedObject.objects.filter(backend_kind=StagedObject.BACKEND_FILESYSTEM, object_key__in=candidates)
                .values_list('object_key', flat=True))
    for staged_path in UploadJob.objects.exclude(staged_path='').values_list('staged_path', flat=True).iterator():
        known.add(Path(staged_path).name)
    return sorted(name for name in candidates if name not in known)


def _already_reported(result: MonitorResult) -> bool:
    """The same finding was sent to the owner within INVARIANT_ALERT_REPEAT_SECONDS
    (default one day). A changed count, a new kind of failure, an alert not yet
    delivered or one marked resolved is always recorded."""
    from core.models import OperationalAlert
    kind = 'invariant_monitor_failed' if result.error else 'invariant_violation'
    repeat = getattr(settings, 'INVARIANT_ALERT_REPEAT_SECONDS', 24 * 60 * 60)
    alert = OperationalAlert.objects.filter(
        dedupe_key=f'invariant:{result.name}', alert_code=f'{kind}.{result.name}', resolved_at__isnull=True,
        delivered_at__gt=timezone.now() - timedelta(seconds=repeat)).first()
    return alert is not None and (alert.detail or {}).get('count') == (None if result.error else result.violations)


def run_monitors(names=None, *, record_alerts=True) -> list[MonitorResult]:
    """Run monitors (all, or the named ones) and record one alert per failing monitor."""
    from core.alerts import record_operational_alert

    results = []
    for name, entry in MONITORS.items():
        if names and name not in names:
            continue
        try:
            violations = entry.check()
            result = MonitorResult(name, entry.rules, len(violations), violations[:SAMPLE])
        except Exception as exc:  # a broken monitor is reported, never hidden as "healthy"
            result = MonitorResult(name, entry.rules, 0, [], error=type(exc).__name__)
        results.append(result)
        if record_alerts and (result.violations or result.error) and not _already_reported(result):
            # The code names the monitor because the Telegram message shows only the code.
            record_operational_alert(
                f"{'invariant_monitor_failed' if result.error else 'invariant_violation'}.{name}",
                severity='critical', dedupe_key=f'invariant:{name}',
                detail=None if result.error else {'count': result.violations},
            )
    return results
