"""Durable upload state, dispatch, reservation, and recovery helpers.

This module owns state transitions that must remain correct when Celery delivers a
message more than once or a worker disappears.  It intentionally performs no
Telegram I/O while a database transaction is open.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from random import uniform
from typing import Iterable, Optional
from uuid import UUID, uuid4
import os
import socket

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from core.models import (
    Bot,
    BotChannelHealth,
    DispatchOutbox,
    ResourceLease,
    ResourceSlot,
    SchedulingAccount,
    StoredFile,
    UploadAttempt,
    UploadEvent,
    UploadJob,
    WorkerRegistration,
)


class UploadExecutionError(Exception):
    """Base error for upload execution controls."""


class InvalidUploadTransition(UploadExecutionError):
    """The requested state transition is not permitted."""


class StaleUploadState(UploadExecutionError):
    """A caller attempted to mutate an old job or attempt generation."""


class CapacityUnavailable(UploadExecutionError):
    """No safe reservation can be acquired now."""


@dataclass(frozen=True)
class AttemptClaim:
    attempt_id: UUID
    ownership_token: UUID
    generation: int


TERMINAL_PHASES = {
    UploadJob.PHASE_COMPLETED,
    UploadJob.PHASE_FAILED,
    UploadJob.PHASE_REVIEW_REQUIRED,
}

SAFE_OWNER_RETRY_PHASES = {UploadJob.PHASE_FAILED}


def _event(job: UploadJob, code: str, *, attempt: Optional[UploadAttempt] = None,
           actor_type: str = 'service', actor_identifier: str = '', detail: Optional[dict] = None) -> UploadEvent:
    return UploadEvent.objects.create(
        upload_job=job,
        upload_attempt=attempt,
        event_code=code,
        actor_type=actor_type,
        actor_identifier=actor_identifier,
        detail=detail or {},
        state_version=job.state_version,
    )


def transition_job(job_id: int, *, expected_version: int, phase: str,
                   status: Optional[str] = None, reason_code: str = '',
                   error_message: Optional[str] = None, next_eligible_at=None,
                   actor_type: str = 'service', actor_identifier: str = '',
                   event_code: str = 'job_transition') -> UploadJob:
    """Make one fenced durable transition and append its audit event."""
    now = timezone.now()
    with transaction.atomic():
        job = UploadJob.objects.select_for_update().get(pk=job_id)
        if job.state_version != expected_version:
            raise StaleUploadState('Upload state changed while this action was pending')
        if job.phase == UploadJob.PHASE_COMPLETED and phase != UploadJob.PHASE_COMPLETED:
            raise InvalidUploadTransition('A completed upload cannot transition again')
        changes = {
            'phase': phase,
            'reason_code': reason_code,
            'phase_started_at': now,
            'next_eligible_at': next_eligible_at,
            'state_version': F('state_version') + 1,
            'updated_at': now,
        }
        if status is not None:
            changes['status'] = status
        if error_message is not None:
            changes['error_message'] = error_message
        updated = UploadJob.objects.filter(pk=job.pk, state_version=expected_version).update(**changes)
        if not updated:
            raise StaleUploadState('Upload state changed while this action was pending')
        job.refresh_from_db()
        _event(job, event_code, actor_type=actor_type, actor_identifier=actor_identifier,
               detail={'phase': phase, 'reason_code': reason_code})
        return job


def create_attempt_and_outbox(job_id: int, *, due_at=None, event_key: Optional[str] = None) -> tuple[UploadAttempt, DispatchOutbox]:
    """Create the next execution attempt and dispatch intent atomically."""
    now = timezone.now()
    with transaction.atomic():
        job = UploadJob.objects.select_for_update().get(pk=job_id)
        if job.phase not in {UploadJob.PHASE_QUEUED, UploadJob.PHASE_RETRY_WAIT}:
            raise InvalidUploadTransition('Only queued uploads can create a delivery attempt')
        latest = job.attempts.order_by('-attempt_number').first()
        attempt_number = (latest.attempt_number if latest else 0) + 1
        generation = (latest.generation if latest else 0) + 1
        attempt = UploadAttempt.objects.create(
            upload_job=job,
            attempt_number=attempt_number,
            generation=generation,
            channel=job.channel,
        )
        job.current_attempt = attempt
        job.phase = UploadJob.PHASE_QUEUED
        job.status = UploadJob.STATUS_PENDING
        job.reason_code = ''
        job.next_eligible_at = due_at or now
        job.state_version += 1
        job.phase_started_at = now
        job.save(update_fields=[
            'current_attempt', 'phase', 'status', 'reason_code', 'next_eligible_at',
            'state_version', 'phase_started_at', 'updated_at',
        ])
        outbox = DispatchOutbox.objects.create(
            upload_job=job,
            upload_attempt=attempt,
            event_key=event_key or f'upload:{job.operation_id}:attempt:{attempt_number}',
            payload={'upload_id': job.pk, 'attempt_id': str(attempt.pk), 'generation': generation},
            due_at=due_at or now,
        )
        _event(job, 'attempt_created', attempt=attempt, detail={'attempt_number': attempt_number})
        return attempt, outbox


def claim_outbox(outbox_id: UUID, *, claim_token: Optional[UUID] = None) -> Optional[DispatchOutbox]:
    """Claim one due delivery intent for a bounded publisher operation."""
    now = timezone.now()
    token = claim_token or uuid4()
    expiry = now + timedelta(seconds=settings.UPLOAD_DISPATCH_LEASE_SECONDS)
    with transaction.atomic():
        outbox = DispatchOutbox.objects.select_for_update().select_related('upload_job').get(pk=outbox_id)
        claimable = outbox.state == DispatchOutbox.STATE_PENDING or (
            outbox.state == DispatchOutbox.STATE_CLAIMED and outbox.claim_expires_at and outbox.claim_expires_at <= now
        )
        if not claimable or outbox.due_at > now:
            return None
        outbox.state = DispatchOutbox.STATE_CLAIMED
        outbox.claim_token = token
        outbox.claim_expires_at = expiry
        outbox.publish_attempts = F('publish_attempts') + 1
        outbox.save(update_fields=['state', 'claim_token', 'claim_expires_at', 'publish_attempts', 'updated_at'])
        outbox.refresh_from_db()
        return outbox


def mark_outbox_published(outbox_id: UUID, claim_token: UUID, delivery_id: str) -> bool:
    """Record broker publication only for the publisher that owns this claim."""
    now = timezone.now()
    updated = DispatchOutbox.objects.filter(
        pk=outbox_id, state=DispatchOutbox.STATE_CLAIMED, claim_token=claim_token,
    ).update(
        state=DispatchOutbox.STATE_PUBLISHED, delivery_id=delivery_id,
        published_at=now, claim_expires_at=None, updated_at=now,
    )
    return bool(updated)


def release_outbox_claim(outbox_id: UUID, claim_token: UUID, error: str, *, delay_seconds: int = 5) -> bool:
    """Return a failed publication to the durable outbox without dropping work."""
    now = timezone.now()
    updated = DispatchOutbox.objects.filter(
        pk=outbox_id, state=DispatchOutbox.STATE_CLAIMED, claim_token=claim_token,
    ).update(
        state=DispatchOutbox.STATE_PENDING,
        due_at=now + timedelta(seconds=delay_seconds),
        claim_token=None,
        claim_expires_at=None,
        last_error=error[:2000],
        updated_at=now,
    )
    return bool(updated)


def publish_outbox_entry(outbox_id: UUID, *, dispatcher=None):
    """Publish one durable intent through the legacy task dispatcher.

    A publish exception does not change the upload to failed: Redis may have accepted
    the task despite a lost acknowledgement.  The due outbox entry remains recovery
    work and the task identifier remains the owner's status lookup key.
    """
    claimed = claim_outbox(outbox_id)
    if claimed is None:
        return None
    try:
        if dispatcher is None:
            from core.tasks import dispatch_upload_job
            dispatcher = dispatch_upload_job

        job = claimed.upload_job
        task = dispatcher(job, task_id=job.task_id or None)
        if not mark_outbox_published(claimed.pk, claimed.claim_token, task.id):
            raise StaleUploadState('Outbox publisher lost its delivery claim')
        UploadJob.objects.filter(pk=job.pk).update(task_id=task.id)
        return task
    except Exception as exc:
        release_outbox_claim(claimed.pk, claimed.claim_token, str(exc))
        UploadJob.objects.filter(pk=claimed.upload_job_id).update(
            reason_code='dispatch_delayed',
            error_message='Upload accepted; background dispatch will retry.',
        )
        raise


def select_fair_outbox_ids(*, limit: int = 50, now=None) -> list[UUID]:
    """Select due publications in rotating user order without allocating capacity.

    This is queue fairness only. Provider/worker/bot capacity remains enforced when
    the worker claims the attempt, so a queue decision can never overbook a slot.
    """
    now = now or timezone.now()
    pending = list(DispatchOutbox.objects.select_related('upload_job').filter(
        Q(state=DispatchOutbox.STATE_PENDING) |
        Q(state=DispatchOutbox.STATE_CLAIMED, claim_expires_at__lte=now),
        due_at__lte=now,
    ).order_by('due_at', 'created_at')[: max(limit * 10, limit)])
    grouped: dict[int, list[DispatchOutbox]] = {}
    for entry in pending:
        grouped.setdefault(entry.upload_job.user_id, []).append(entry)
    if not grouped:
        return []
    with transaction.atomic():
        accounts = {}
        for user_id in grouped:
            account, _ = SchedulingAccount.objects.select_for_update().get_or_create(
                account_key=f'user:{user_id}', defaults={'user_id': user_id},
            )
            accounts[user_id] = account
        ordered_users = sorted(grouped, key=lambda user_id: (accounts[user_id].queue_sequence, user_id))
        for account in accounts.values():
            account.scheduling_credit_bytes += settings.UPLOAD_FAIR_QUANTUM_BYTES * account.weight
            account.save(update_fields=['scheduling_credit_bytes', 'updated_at'])
        selected = []
        for user_id in ordered_users:
            if not grouped[user_id] or len(selected) >= limit:
                continue
            entry = grouped[user_id][0]
            account = accounts[user_id]
            cost = max(entry.upload_job.size_bytes, settings.UPLOAD_MIN_COST_BYTES)
            aged = entry.upload_job.created_at <= now - timedelta(seconds=settings.UPLOAD_AGING_SECONDS)
            if account.scheduling_credit_bytes < cost and not aged:
                continue
            selected.append(entry.pk)
            account.scheduling_credit_bytes = max(0, account.scheduling_credit_bytes - cost)
            if aged:
                account.aging_reservation_until = now + timedelta(seconds=settings.UPLOAD_AGING_HOLD_SECONDS)
            account.queue_sequence = max(a.queue_sequence for a in accounts.values()) + 1
            account.save(update_fields=[
                'queue_sequence', 'scheduling_credit_bytes', 'aging_reservation_until', 'updated_at',
            ])
        return selected


def defer_attempt_for_capacity(job_id: int, attempt_id: UUID, *, delay_seconds: int = 2) -> DispatchOutbox:
    """Return an unclaimed attempt to the durable queue when capacity is unavailable."""
    now = timezone.now()
    with transaction.atomic():
        job = UploadJob.objects.select_for_update().get(pk=job_id)
        if job.current_attempt_id != attempt_id or job.phase != UploadJob.PHASE_QUEUED:
            raise StaleUploadState('Only the current queued attempt can be deferred')
        job.next_eligible_at = now + timedelta(seconds=delay_seconds)
        job.reason_code = 'capacity_wait'
        job.save(update_fields=['next_eligible_at', 'reason_code', 'updated_at'])
        return DispatchOutbox.objects.create(
            upload_job=job, upload_attempt_id=attempt_id,
            event_key=f'capacity-wait:{attempt_id}:{uuid4()}',
            payload={'upload_id': job.pk, 'attempt_id': str(attempt_id), 'reason': 'capacity_wait'},
            due_at=job.next_eligible_at,
        )


def register_worker(*, host_identifier: str, process_identifier: str,
                    storage_domains: Iterable[str], capabilities: Optional[dict] = None,
                    configured_capacity: Optional[int] = None) -> WorkerRegistration:
    """Create a process incarnation used by resource leases and routing."""
    return WorkerRegistration.objects.create(
        host_identifier=host_identifier,
        process_identifier=process_identifier,
        storage_domains=list(storage_domains),
        capabilities=capabilities or {},
        configured_capacity=configured_capacity or settings.UPLOAD_WORKER_CONCURRENCY,
        last_heartbeat_at=timezone.now(),
    )


def heartbeat_worker(worker_id: UUID) -> bool:
    return bool(WorkerRegistration.objects.filter(
        pk=worker_id, state=WorkerRegistration.STATE_ACTIVE,
    ).update(last_heartbeat_at=timezone.now()))


def mark_stale_workers_offline(*, max_age_seconds: int | None = None) -> int:
    """Mark silent worker incarnations offline; their leases are handled separately."""
    max_age_seconds = max_age_seconds or settings.UPLOAD_LEASE_SECONDS
    cutoff = timezone.now() - timedelta(seconds=max_age_seconds)
    return WorkerRegistration.objects.filter(
        state=WorkerRegistration.STATE_ACTIVE,
        last_heartbeat_at__lt=cutoff,
    ).update(state=WorkerRegistration.STATE_OFFLINE)


def current_worker_registration() -> WorkerRegistration:
    """Return a local worker incarnation for backward-compatible Celery tasks.

    Production multi-host deployments should register a stable explicit incarnation
    at worker startup. This fallback keeps one-host workers inside the same fenced
    claim protocol while that owner service is introduced.
    """
    host_identifier = socket.gethostname()
    process_identifier = getattr(settings, 'UPLOAD_WORKER_ID', '') or str(os.getpid())
    worker = WorkerRegistration.objects.filter(
        host_identifier=host_identifier,
        process_identifier=process_identifier,
        state=WorkerRegistration.STATE_ACTIVE,
    ).order_by('-last_heartbeat_at').first()
    if worker:
        heartbeat_worker(worker.pk)
        return worker
    return register_worker(
        host_identifier=host_identifier,
        process_identifier=process_identifier,
        storage_domains=[getattr(settings, 'UPLOAD_STAGING_DOMAIN', 'local')],
        capabilities={'legacy_celery_task': True},
    )


def _ensure_slots(resource_type: str, identifier: str, count: int) -> None:
    """Idempotently materialise a small, database-backed capacity pool."""
    for number in range(1, count + 1):
        try:
            ResourceSlot.objects.get_or_create(
                resource_type=resource_type, resource_identifier=identifier,
                slot_number=number,
            )
        except IntegrityError:
            # A competing scheduler created the same unique slot first.
            continue


def reserve_transfer_capacity(job: UploadJob, attempt: UploadAttempt, worker: WorkerRegistration) -> list[ResourceLease]:
    """Atomically reserve the cross-process capacity required before provider I/O.

    The reservation is deliberately made before `send_intent_at`. A capacity miss
    is safe to retry because no Telegram send has been attempted yet.
    """
    resource_specs = [
        (ResourceSlot.TYPE_POOL, 'global-upload', settings.UPLOAD_GLOBAL_CONCURRENCY),
        (ResourceSlot.TYPE_WORKER, str(worker.pk), settings.UPLOAD_WORKER_CONCURRENCY),
        (ResourceSlot.TYPE_CHANNEL, str(job.channel_id), settings.UPLOAD_CHANNEL_CONCURRENCY),
        (ResourceSlot.TYPE_POOL, f'user:{job.user_id}', settings.UPLOAD_USER_CONCURRENCY),
    ]
    for kind, identifier, count in resource_specs:
        _ensure_slots(kind, identifier, count)
    now = timezone.now()
    expiry = now + timedelta(seconds=settings.UPLOAD_LEASE_SECONDS)
    with transaction.atomic():
        account, _ = SchedulingAccount.objects.select_for_update().get_or_create(
            account_key=f'user:{job.user_id}', defaults={'user_id': job.user_id},
        )
        global_account, _ = SchedulingAccount.objects.select_for_update().get_or_create(
            account_key='global-upload', defaults={'service_class': SchedulingAccount.SERVICE_INTERACTIVE},
        )
        if account.active_bytes + job.size_bytes > settings.UPLOAD_USER_ACTIVE_BYTES:
            raise CapacityUnavailable('user_active_byte_budget')
        if global_account.active_bytes + job.size_bytes > settings.UPLOAD_GLOBAL_ACTIVE_BYTES:
            raise CapacityUnavailable('global_active_byte_budget')
        leases = []
        # Lock candidates in a fixed order. This avoids lock-order deadlocks among workers.
        for kind, identifier, _count in sorted(resource_specs):
            slot = ResourceSlot.objects.select_for_update().filter(
                resource_type=kind, resource_identifier=identifier,
                state=ResourceSlot.STATE_AVAILABLE,
            ).exclude(leases__state=ResourceLease.STATE_ACTIVE).order_by('slot_number').first()
            if slot is None:
                raise CapacityUnavailable(f'{kind}:{identifier}')
            leases.append(ResourceLease.objects.create(
                slot=slot, upload_attempt=attempt, worker=worker,
                owner_incarnation_id=worker.incarnation_id, expires_at=expiry,
            ))
        account.active_slots = F('active_slots') + 1
        account.active_bytes = F('active_bytes') + job.size_bytes
        account.save(update_fields=['active_slots', 'active_bytes', 'updated_at'])
        global_account.active_slots = F('active_slots') + 1
        global_account.active_bytes = F('active_bytes') + job.size_bytes
        global_account.save(update_fields=['active_slots', 'active_bytes', 'updated_at'])
        return leases


def release_attempt_capacity(attempt_id: UUID, *, reason: str) -> int:
    """Release known-complete reservations and return user capacity exactly once."""
    now = timezone.now()
    with transaction.atomic():
        attempt = UploadAttempt.objects.select_for_update().select_related('upload_job').get(pk=attempt_id)
        leases = list(ResourceLease.objects.select_for_update().filter(
            upload_attempt=attempt, state=ResourceLease.STATE_ACTIVE,
        ))
        if not leases:
            return 0
        ResourceLease.objects.filter(pk__in=[lease.pk for lease in leases]).update(
            state=ResourceLease.STATE_RELEASED, released_at=now, release_reason=reason,
        )
        account = SchedulingAccount.objects.select_for_update().filter(
            account_key=f'user:{attempt.upload_job.user_id}'
        ).first()
        if account:
            account.active_slots = max(0, account.active_slots - 1)
            account.active_bytes = max(0, account.active_bytes - attempt.upload_job.size_bytes)
            account.save(update_fields=['active_slots', 'active_bytes', 'updated_at'])
        global_account = SchedulingAccount.objects.select_for_update().filter(account_key='global-upload').first()
        if global_account:
            global_account.active_slots = max(0, global_account.active_slots - 1)
            global_account.active_bytes = max(0, global_account.active_bytes - attempt.upload_job.size_bytes)
            global_account.save(update_fields=['active_slots', 'active_bytes', 'updated_at'])
        return len(leases)


def renew_attempt_leases(attempt_id: UUID) -> int:
    """Renew all active reservations for a still-running transfer attempt."""
    now = timezone.now()
    expiry = now + timedelta(seconds=settings.UPLOAD_LEASE_SECONDS)
    return ResourceLease.objects.filter(
        upload_attempt_id=attempt_id, state=ResourceLease.STATE_ACTIVE,
    ).update(
        expires_at=expiry,
        updated_at=now,
    )


def reserve_bot_for_attempt(attempt_id: UUID) -> Bot:
    """Choose and lease one healthy bot for a channel before any send is issued."""
    now = timezone.now()
    with transaction.atomic():
        attempt = UploadAttempt.objects.select_for_update().get(pk=attempt_id)
        for bot in Bot.objects.filter(is_active=True).order_by('file_count', 'id'):
            health, _ = BotChannelHealth.objects.select_for_update().get_or_create(
                bot=bot, channel=attempt.channel,
            )
            if health.membership_state == BotChannelHealth.MEMBERSHIP_DENIED:
                continue
            if health.cooldown_until and health.cooldown_until > now:
                continue
            _ensure_slots(ResourceSlot.TYPE_BOT, str(bot.pk), settings.UPLOAD_BOT_CONCURRENCY)
            slot = ResourceSlot.objects.select_for_update().filter(
                resource_type=ResourceSlot.TYPE_BOT, resource_identifier=str(bot.pk),
                state=ResourceSlot.STATE_AVAILABLE,
            ).exclude(leases__state=ResourceLease.STATE_ACTIVE).order_by('slot_number').first()
            if slot is None:
                continue
            ResourceLease.objects.create(
                slot=slot, upload_attempt=attempt, worker=attempt.worker,
                owner_incarnation_id=attempt.worker.incarnation_id if attempt.worker_id else None,
                expires_at=now + timedelta(seconds=settings.UPLOAD_LEASE_SECONDS),
            )
            attempt.bot = bot
            attempt.transport = 'bot'
            attempt.save(update_fields=['bot', 'transport', 'updated_at'])
            return bot
    raise CapacityUnavailable('no_healthy_bot_slot')


def reserve_session_for_attempt(attempt_id: UUID, *, session_alias: str = 'primary') -> ResourceLease:
    """Reserve one bounded transfer slot on the shared Telegram user session."""
    now = timezone.now()
    _ensure_slots(
        ResourceSlot.TYPE_SESSION,
        session_alias,
        settings.TELEGRAM_SESSION_TRANSFER_CONCURRENCY,
    )
    with transaction.atomic():
        attempt = UploadAttempt.objects.select_for_update().get(pk=attempt_id)
        slot = ResourceSlot.objects.select_for_update().filter(
            resource_type=ResourceSlot.TYPE_SESSION,
            resource_identifier=session_alias,
            state=ResourceSlot.STATE_AVAILABLE,
        ).exclude(leases__state=ResourceLease.STATE_ACTIVE).first()
        if slot is None:
            raise CapacityUnavailable('telegram_user_session_busy')
        lease = ResourceLease.objects.create(
            slot=slot, upload_attempt=attempt, worker=attempt.worker,
            owner_incarnation_id=attempt.worker.incarnation_id if attempt.worker_id else None,
            expires_at=now + timedelta(seconds=settings.UPLOAD_LEASE_SECONDS),
        )
        attempt.session_alias = session_alias
        attempt.transport = 'user_client'
        attempt.save(update_fields=['session_alias', 'transport', 'updated_at'])
        return lease


def claim_attempt(job_id: int, attempt_id: UUID, *, worker: WorkerRegistration) -> AttemptClaim:
    """Fence one current queued attempt before any provider send intent exists."""
    now = timezone.now()
    with transaction.atomic():
        job = UploadJob.objects.select_for_update().get(pk=job_id)
        if job.current_attempt_id != attempt_id or job.phase != UploadJob.PHASE_QUEUED:
            raise StaleUploadState('Attempt is no longer the current queued upload')
        attempt = UploadAttempt.objects.select_for_update().get(pk=attempt_id)
        if attempt.outcome != UploadAttempt.OUTCOME_PENDING:
            raise StaleUploadState('Attempt already has an outcome')
        reserve_transfer_capacity(job, attempt, worker)
        attempt.worker = worker
        attempt.started_at = now
        attempt.save(update_fields=['worker', 'started_at', 'updated_at'])
        if job.size_bytes > settings.BOT_UPLOAD_MAX_SIZE:
            reserve_session_for_attempt(attempt.pk)
        else:
            reserve_bot_for_attempt(attempt.pk)
        job.phase = UploadJob.PHASE_TRANSFERRING
        job.status = UploadJob.STATUS_PROCESSING
        job.phase_started_at = now
        job.state_version += 1
        job.save(update_fields=['phase', 'status', 'phase_started_at', 'state_version', 'updated_at'])
        _event(job, 'attempt_claimed', attempt=attempt, actor_identifier=str(worker.pk))
        return AttemptClaim(attempt.pk, attempt.ownership_token, attempt.generation)


def record_send_intent(claim: AttemptClaim) -> UploadAttempt:
    now = timezone.now()
    updated = UploadAttempt.objects.filter(
        pk=claim.attempt_id, ownership_token=claim.ownership_token,
        generation=claim.generation, send_intent_at__isnull=True, outcome=UploadAttempt.OUTCOME_PENDING,
    ).update(send_intent_at=now, updated_at=now)
    if not updated:
        raise StaleUploadState('Attempt ownership expired before send intent')
    return UploadAttempt.objects.get(pk=claim.attempt_id)


def mark_attempt_unknown(claim: AttemptClaim, reason_code: str) -> UploadJob:
    """Enter reconciliation. It never schedules an automatic resend."""
    now = timezone.now()
    with transaction.atomic():
        attempt = UploadAttempt.objects.select_for_update().get(pk=claim.attempt_id)
        if attempt.ownership_token != claim.ownership_token or attempt.generation != claim.generation:
            raise StaleUploadState('Attempt ownership is stale')
        job = UploadJob.objects.select_for_update().get(pk=attempt.upload_job_id)
        if (job.current_attempt_id != attempt.pk or job.phase != UploadJob.PHASE_TRANSFERRING
                or attempt.outcome != UploadAttempt.OUTCOME_PENDING or not attempt.send_intent_at):
            raise StaleUploadState('Attempt is no longer awaiting a provider outcome')
        attempt.outcome = UploadAttempt.OUTCOME_UNKNOWN
        attempt.outcome_code = reason_code
        attempt.finished_at = now
        attempt.retry_eligible = False
        attempt.save(update_fields=['outcome', 'outcome_code', 'finished_at', 'retry_eligible', 'updated_at'])
        job.phase = UploadJob.PHASE_RECONCILING
        job.status = UploadJob.STATUS_PROCESSING
        job.reason_code = reason_code
        job.reconciliation_started_at = now
        job.phase_started_at = now
        job.state_version += 1
        job.save(update_fields=[
            'phase', 'status', 'reason_code', 'reconciliation_started_at',
            'phase_started_at', 'state_version', 'updated_at',
        ])
        _event(job, 'attempt_outcome_unknown', attempt=attempt, detail={'reason_code': reason_code})
        return job


def finalize_attempt_success(claim: AttemptClaim, *, provider_receipt: dict, bot=None,
                             reconciled: bool = False) -> UploadJob:
    """Commit provider evidence and file result under the current attempt fence."""
    now = timezone.now()
    with transaction.atomic():
        attempt = UploadAttempt.objects.select_for_update().get(pk=claim.attempt_id)
        if attempt.ownership_token != claim.ownership_token or attempt.generation != claim.generation:
            raise StaleUploadState('Attempt ownership is stale')
        job = UploadJob.objects.select_for_update().get(pk=attempt.upload_job_id)
        expected_outcome = UploadAttempt.OUTCOME_UNKNOWN if reconciled else UploadAttempt.OUTCOME_PENDING
        expected_phases = (
            {UploadJob.PHASE_RECONCILING, UploadJob.PHASE_REVIEW_REQUIRED}
            if reconciled else {UploadJob.PHASE_TRANSFERRING}
        )
        if (job.current_attempt_id != attempt.pk or job.phase not in expected_phases
                or attempt.outcome != expected_outcome or not attempt.send_intent_at):
            raise StaleUploadState('Attempt is no longer eligible to confirm a delivery')
        if attempt.channel_id != job.channel_id:
            raise InvalidUploadTransition('Attempt channel no longer matches the upload channel')
        if reconciled and provider_receipt.get('size_bytes') != job.size_bytes:
            raise InvalidUploadTransition('Recovered document size does not match the upload')
        if reconciled and provider_receipt.get('operation_id') != str(attempt.operation_id):
            raise InvalidUploadTransition('Recovered receipt does not match the upload attempt')

        message_id = int(provider_receipt['message_id'])
        files = StoredFile.all_objects.select_for_update()
        try:
            # Recover a historical row even if the Bot API and Telethon use different file IDs.
            stored_file = files.get(channel_id=job.channel_id, message_id=message_id)
        except StoredFile.DoesNotExist:
            stored_file, _ = files.get_or_create(
                file_id=str(provider_receipt['file_id']),
                defaults={
                    'message_id': message_id, 'original_filename': job.original_filename,
                    'mime_type': job.mime_type, 'size_bytes': job.size_bytes,
                    'uploader_id': job.user_id, 'api_key_id': job.api_key_id, 'channel_id': job.channel_id,
                    'bot': bot, 'is_large_file': provider_receipt['transport'] != 'bot',
                },
            )
        except StoredFile.MultipleObjectsReturned:
            raise InvalidUploadTransition('Several stored files reference the same provider message') from None
        if (stored_file.deleted_at or stored_file.purged_at or stored_file.channel_id != job.channel_id
                or stored_file.message_id != message_id or stored_file.uploader_id != job.user_id
                or stored_file.api_key_id != job.api_key_id or stored_file.size_bytes != job.size_bytes):
            raise InvalidUploadTransition('Provider file identity conflicts with an existing record')
        attempt.provider_receipt = provider_receipt
        attempt.outcome = UploadAttempt.OUTCOME_CONFIRMED_SUCCESS
        attempt.outcome_code = ''
        attempt.finished_at = now
        attempt.save(update_fields=['provider_receipt', 'outcome', 'outcome_code', 'finished_at', 'updated_at'])
        job.stored_file = stored_file
        job.status = UploadJob.STATUS_SUCCESS
        job.phase = UploadJob.PHASE_COMPLETED
        job.reason_code = ''
        job.error_message = ''
        job.verification_evidence = {
            **job.verification_evidence,
            'provider_receipt': provider_receipt,
            'database_finalized_at': now.isoformat(),
        }
        job.phase_started_at = now
        job.state_version += 1
        job.save(update_fields=[
            'stored_file', 'status', 'phase', 'reason_code', 'error_message',
            'verification_evidence', 'phase_started_at', 'state_version', 'updated_at',
        ])
        if job.staged_object_id:
            job.staged_object.state = 'cleanup_pending'
            job.staged_object.cleanup_requested_at = now
            job.staged_object.save(update_fields=['state', 'cleanup_requested_at', 'updated_at'])
        _event(job, 'attempt_confirmed_success', attempt=attempt, detail={'stored_file_id': stored_file.pk})
        release_attempt_capacity(attempt.pk, reason='confirmed_success')
        return job


def mark_attempt_confirmed_failure(claim: AttemptClaim, *, reason_code: str, message: str,
                                  retry_eligible: bool = True) -> UploadJob:
    """Record a confirmed non-delivery failure and schedule bounded retry work."""
    now = timezone.now()
    with transaction.atomic():
        attempt = UploadAttempt.objects.select_for_update().get(pk=claim.attempt_id)
        if attempt.ownership_token != claim.ownership_token or attempt.generation != claim.generation:
            raise StaleUploadState('Attempt ownership is stale')
        job = UploadJob.objects.select_for_update().get(pk=attempt.upload_job_id)
        if (job.current_attempt_id != attempt.pk or job.phase != UploadJob.PHASE_TRANSFERRING
                or attempt.outcome != UploadAttempt.OUTCOME_PENDING):
            raise StaleUploadState('Attempt is no longer awaiting a provider outcome')
        retry_after = None
        delays = settings.UPLOAD_RETRY_DELAYS_SECONDS
        if retry_eligible and 1 <= attempt.attempt_number <= len(delays):
            jitter = settings.UPLOAD_RETRY_JITTER_RATIO
            delay = max(1, delays[attempt.attempt_number - 1] * uniform(1 - jitter, 1 + jitter))
            scheduled = now + timedelta(seconds=delay)
            if scheduled <= job.created_at + timedelta(seconds=settings.UPLOAD_RETRY_WINDOW_SECONDS):
                retry_after = scheduled
        if retry_after:
            phase = UploadJob.PHASE_RETRY_WAIT
            status = UploadJob.STATUS_PENDING
        else:
            phase = UploadJob.PHASE_FAILED
            status = UploadJob.STATUS_FAILED
        attempt.outcome = UploadAttempt.OUTCOME_CONFIRMED_FAILURE
        attempt.outcome_code = reason_code
        attempt.retry_eligible = retry_after is not None
        attempt.retry_after_at = retry_after
        attempt.finished_at = now
        attempt.save(update_fields=[
            'outcome', 'outcome_code', 'retry_eligible', 'retry_after_at', 'finished_at', 'updated_at',
        ])
        job.phase = phase
        job.status = status
        job.reason_code = reason_code
        job.error_message = message
        job.next_eligible_at = retry_after
        job.phase_started_at = now
        job.state_version += 1
        job.save(update_fields=[
            'phase', 'status', 'reason_code', 'error_message', 'next_eligible_at',
            'phase_started_at', 'state_version', 'updated_at',
        ])
        _event(job, 'attempt_confirmed_failure', attempt=attempt, detail={'reason_code': reason_code})
        release_attempt_capacity(attempt.pk, reason=reason_code)
        return job


def release_expired_leases(*, now=None) -> int:
    """Fence expired capacity. Sending attempts are quarantined for reconciliation."""
    now = now or timezone.now()
    expired = ResourceLease.objects.filter(state=ResourceLease.STATE_ACTIVE, expires_at__lte=now)
    attempt_ids = list(expired.order_by().values_list('upload_attempt_id', flat=True).distinct())
    released = 0
    for attempt_id in attempt_ids:
        with transaction.atomic():
            attempt = UploadAttempt.objects.select_for_update().get(pk=attempt_id)
            if not expired.select_for_update().filter(upload_attempt_id=attempt_id).exists():
                continue
            released += release_attempt_capacity(attempt.pk, reason='lease_expired')
            if attempt.outcome != UploadAttempt.OUTCOME_PENDING:
                continue
            claim = AttemptClaim(attempt.pk, attempt.ownership_token, attempt.generation)
            if attempt.send_intent_at:
                mark_attempt_unknown(claim, 'worker_lease_expired')
            else:
                # No provider side effect is possible after this ownership fence changes.
                mark_attempt_confirmed_failure(
                    claim, reason_code='worker_lost_before_send',
                    message='Transfer worker stopped before sending. Retry scheduled.',
                )
            attempt.ownership_token = uuid4()
            attempt.save(update_fields=['ownership_token', 'updated_at'])
    return released


def ensure_bot_channel_health(bot_id: int, channel_id: int) -> BotChannelHealth:
    health, _ = BotChannelHealth.objects.get_or_create(bot_id=bot_id, channel_id=channel_id)
    return health


def record_bot_channel_result(bot_id: int, channel_id: int, *, success: bool,
                              category: str = '') -> BotChannelHealth:
    """Persist bot/channel evidence so all workers make the same next decision."""
    now = timezone.now()
    with transaction.atomic():
        health, _ = BotChannelHealth.objects.select_for_update().get_or_create(
            bot_id=bot_id, channel_id=channel_id,
        )
        if success:
            health.membership_state = BotChannelHealth.MEMBERSHIP_VERIFIED
            health.verified_at = now
            health.verification_expires_at = now + timedelta(seconds=getattr(settings, 'TELEGRAM_BOT_MEMBERSHIP_CACHE_SECONDS', 86400))
            health.cooldown_until = None
            health.error_category = ''
        else:
            health.error_category = category or 'telegram_error'
            health.last_error_at = now
            health.cooldown_until = now + timedelta(seconds=getattr(settings, 'TELEGRAM_BOT_COOLDOWN_SECONDS', 300))
            if category in {'permission_denied', 'channel_not_found'}:
                health.membership_state = BotChannelHealth.MEMBERSHIP_DENIED
        health.save()
        return health


def reconcile_unknown_attempts(*, now=None, limit: int = 50) -> int:
    """Escalate aged unknown provider outcomes. It deliberately never resends."""
    now = now or timezone.now()
    cutoff = now - timedelta(seconds=settings.UPLOAD_REVIEW_AFTER_SECONDS)
    with transaction.atomic():
        jobs = list(UploadJob.objects.select_for_update(of=('self',)).filter(
            phase=UploadJob.PHASE_RECONCILING,
            reconciliation_started_at__lte=cutoff,
            current_attempt__outcome=UploadAttempt.OUTCOME_UNKNOWN,
        ).order_by('reconciliation_started_at')[:limit])
        for job in jobs:
            job.phase = UploadJob.PHASE_REVIEW_REQUIRED
            job.status = UploadJob.STATUS_FAILED
            job.reason_code = 'provider_outcome_unresolved'
            job.error_message = 'Telegram outcome could not be confirmed; staff review is required before any resend.'
            job.phase_started_at = now
            job.state_version += 1
            job.save(update_fields=[
                'phase', 'status', 'reason_code', 'error_message', 'phase_started_at',
                'state_version', 'updated_at',
            ])
            _event(job, 'provider_outcome_review_required', attempt=job.current_attempt)
        return len(jobs)


def confirm_reconciled_attempt(attempt_id: UUID, provider_receipt: dict) -> UploadJob:
    """Complete an unknown attempt only when an exact provider receipt is found."""
    attempt = UploadAttempt.objects.get(pk=attempt_id)
    claim = AttemptClaim(attempt.pk, attempt.ownership_token, attempt.generation)
    return finalize_attempt_success(claim, provider_receipt=provider_receipt, reconciled=True)
