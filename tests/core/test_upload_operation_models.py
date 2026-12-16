from datetime import timedelta

from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from unittest.mock import patch

from core.models import (
    Bot,
    BotChannelHealth,
    DispatchOutbox,
    ResourceLease,
    ResourceSlot,
    SchedulingAccount,
    StagedObject,
    TelegramChannel,
    UploadAttempt,
    UploadEvent,
    UploadJob,
    User,
    WorkerRegistration,
)


class UploadOperationModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='operation-owner', password='test-password')
        self.channel = TelegramChannel.objects.create(name='operations', chat_id='-1009001')
        self.job = UploadJob.objects.create(
            user=self.user,
            original_filename='report.pdf',
            mime_type='application/pdf',
            size_bytes=123,
            staged_path='upload_staging/report.pdf',
            channel=self.channel,
        )

    def test_job_has_a_stable_operation_identity_without_changing_legacy_status(self):
        self.assertIsNotNone(self.job.operation_id)
        self.assertEqual(self.job.status, UploadJob.STATUS_PENDING)
        self.assertEqual(self.job.phase, UploadJob.PHASE_QUEUED)
        self.assertEqual(self.job.state_version, 1)

        other = UploadJob.objects.create(
            user=self.user,
            original_filename='other.pdf',
            mime_type='application/pdf',
            size_bytes=456,
            staged_path='upload_staging/other.pdf',
            channel=self.channel,
        )
        self.assertNotEqual(self.job.operation_id, other.operation_id)

    def test_operation_records_link_to_one_job_and_keep_execution_evidence(self):
        staged = StagedObject.objects.create(
            upload_job=self.job,
            backend_kind=StagedObject.BACKEND_FILESYSTEM,
            backend_alias='local-primary',
            object_key='uploads/report.pdf',
            storage_domain='single-host',
            expected_size_bytes=self.job.size_bytes,
            actual_size_bytes=self.job.size_bytes,
            sha256='a' * 64,
            state=StagedObject.STATE_READY,
        )
        worker = WorkerRegistration.objects.create(
            host_identifier='host-a',
            process_identifier='celery-1',
            storage_domains=['single-host'],
        )
        bot = Bot.objects.create(name='bot-a', token='token-a', username='bot_a')
        attempt = UploadAttempt.objects.create(
            upload_job=self.job,
            attempt_number=1,
            transport='bot',
            bot=bot,
            channel=self.channel,
            worker=worker,
        )
        self.job.staged_object = staged
        self.job.current_attempt = attempt
        self.job.save(update_fields=['staged_object', 'current_attempt'])

        DispatchOutbox.objects.create(
            upload_job=self.job,
            upload_attempt=attempt,
            event_key=f'upload-dispatch:{self.job.operation_id}:1',
            payload={'upload_job_id': self.job.pk, 'attempt_id': str(attempt.pk)},
        )
        UploadEvent.objects.create(
            upload_job=self.job,
            upload_attempt=attempt,
            event_code='attempt.created',
            state_version=self.job.state_version,
        )

        self.assertEqual(self.job.staged_objects.get(), staged)
        self.assertEqual(self.job.attempts.get(), attempt)
        self.assertEqual(self.job.dispatch_outbox_entries.get().upload_attempt, attempt)
        self.assertEqual(self.job.events.get().event_code, 'attempt.created')

    def test_resource_slot_allows_only_one_active_lease(self):
        worker = WorkerRegistration.objects.create(host_identifier='host-b', process_identifier='celery-2')
        attempt_one = UploadAttempt.objects.create(
            upload_job=self.job,
            attempt_number=1,
            worker=worker,
        )
        attempt_two = UploadAttempt.objects.create(
            upload_job=self.job,
            attempt_number=2,
            worker=worker,
        )
        slot = ResourceSlot.objects.create(
            resource_type=ResourceSlot.TYPE_WORKER,
            resource_identifier=str(worker.pk),
        )
        ResourceLease.objects.create(
            slot=slot,
            upload_attempt=attempt_one,
            worker=worker,
            expires_at=timezone.now() + timedelta(seconds=90),
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ResourceLease.objects.create(
                    slot=slot,
                    upload_attempt=attempt_two,
                    worker=worker,
                    expires_at=timezone.now() + timedelta(seconds=90),
                )

    def test_bot_health_and_scheduling_accounts_are_shared_records(self):
        bot = Bot.objects.create(name='bot-b', token='token-b', username='bot_b')
        health = BotChannelHealth.objects.create(
            bot=bot,
            channel=self.channel,
            membership_state=BotChannelHealth.MEMBERSHIP_VERIFIED,
        )
        account = SchedulingAccount.objects.create(
            account_key=f'user:{self.user.pk}',
            user=self.user,
            scheduling_credit_bytes=16 * 1024 * 1024,
            active_bytes=self.job.size_bytes,
        )

        self.assertEqual(health.bot, bot)
        self.assertEqual(account.user, self.user)
        self.assertEqual(account.service_class, SchedulingAccount.SERVICE_INTERACTIVE)

    def test_bot_selection_skips_cooled_down_or_denied_bots_and_claims_capacity(self):
        from core.upload_execution import reserve_bot_for_attempt

        denied = Bot.objects.create(name='denied', token='token-denied', username='denied_bot')
        healthy = Bot.objects.create(name='healthy', token='token-healthy', username='healthy_bot')
        BotChannelHealth.objects.create(
            bot=denied, channel=self.channel,
            membership_state=BotChannelHealth.MEMBERSHIP_DENIED,
            cooldown_until=timezone.now() + timedelta(minutes=5),
        )
        attempt = UploadAttempt.objects.create(upload_job=self.job, attempt_number=1, channel=self.channel)

        with patch('core.upload_execution.settings.UPLOAD_BOT_CONCURRENCY', 1):
            selected = reserve_bot_for_attempt(attempt.pk)

        self.assertEqual(selected.pk, healthy.pk)
        self.assertEqual(ResourceLease.objects.get(upload_attempt=attempt).slot.resource_identifier, str(healthy.pk))

    def test_old_unknown_send_is_escalated_for_review_without_a_resend(self):
        from core.upload_execution import reconcile_unknown_attempts

        attempt = UploadAttempt.objects.create(
            upload_job=self.job, attempt_number=1,
            outcome=UploadAttempt.OUTCOME_UNKNOWN,
        )
        self.job.current_attempt = attempt
        self.job.phase = UploadJob.PHASE_RECONCILING
        self.job.reconciliation_started_at = timezone.now() - timedelta(seconds=120)
        self.job.save(update_fields=['current_attempt', 'phase', 'reconciliation_started_at'])

        with patch('core.upload_execution.settings.UPLOAD_REVIEW_AFTER_SECONDS', 60):
            reviewed = reconcile_unknown_attempts()

        self.job.refresh_from_db()
        self.assertEqual(reviewed, 1)
        self.assertEqual(self.job.phase, UploadJob.PHASE_REVIEW_REQUIRED)
        self.assertEqual(self.job.status, UploadJob.STATUS_FAILED)

    def test_bot_result_updates_shared_channel_health(self):
        from core.upload_execution import record_bot_channel_result

        bot = Bot.objects.create(name='health', token='token-health', username='health_bot')
        record_bot_channel_result(bot.pk, self.channel.pk, success=False, category='permission_denied')
        health = BotChannelHealth.objects.get(bot=bot, channel=self.channel)
        self.assertEqual(health.membership_state, BotChannelHealth.MEMBERSHIP_DENIED)
        self.assertIsNotNone(health.cooldown_until)

        record_bot_channel_result(bot.pk, self.channel.pk, success=True)
        health.refresh_from_db()
        self.assertEqual(health.membership_state, BotChannelHealth.MEMBERSHIP_VERIFIED)
        self.assertIsNone(health.cooldown_until)

    def test_global_active_byte_budget_rejects_new_transfer_reservation(self):
        from core.upload_execution import CapacityUnavailable, reserve_transfer_capacity

        worker = WorkerRegistration.objects.create(host_identifier='capacity', process_identifier='one')
        attempt = UploadAttempt.objects.create(upload_job=self.job, attempt_number=1)
        SchedulingAccount.objects.create(account_key='global-upload', active_bytes=self.job.size_bytes)

        with patch('core.upload_execution.settings.UPLOAD_GLOBAL_ACTIVE_BYTES', self.job.size_bytes):
            with self.assertRaises(CapacityUnavailable):
                reserve_transfer_capacity(self.job, attempt, worker)

    def test_stale_worker_is_marked_offline(self):
        from core.upload_execution import mark_stale_workers_offline

        worker = WorkerRegistration.objects.create(
            host_identifier='stale', process_identifier='worker',
            last_heartbeat_at=timezone.now() - timedelta(seconds=120),
        )
        self.assertEqual(mark_stale_workers_offline(max_age_seconds=60), 1)
        worker.refresh_from_db()
        self.assertEqual(worker.state, WorkerRegistration.STATE_OFFLINE)

    def test_fair_dispatch_selection_rotates_between_users(self):
        from core.upload_execution import create_attempt_and_outbox, select_fair_outbox_ids

        other_user = User.objects.create_user(username='other-owner', password='test-password')
        other_job = UploadJob.objects.create(
            user=other_user, original_filename='other.bin', mime_type='application/octet-stream',
            size_bytes=1, staged_path='upload_staging/other.bin', channel=self.channel,
        )
        _attempt_one, first_outbox = create_attempt_and_outbox(self.job.pk)
        _attempt_two, second_outbox = create_attempt_and_outbox(other_job.pk)

        selected = select_fair_outbox_ids(limit=2)

        self.assertEqual(set(selected), {first_outbox.pk, second_outbox.pk})

    def test_capacity_deferral_keeps_the_same_attempt_durably_queued(self):
        from core.upload_execution import create_attempt_and_outbox, defer_attempt_for_capacity

        attempt, _outbox = create_attempt_and_outbox(self.job.pk)
        deferred = defer_attempt_for_capacity(self.job.pk, attempt.pk)

        self.job.refresh_from_db()
        self.assertEqual(self.job.current_attempt_id, attempt.pk)
        self.assertEqual(self.job.phase, UploadJob.PHASE_QUEUED)
        self.assertEqual(deferred.upload_attempt_id, attempt.pk)

    @override_settings(TELEGRAM_SESSION_TRANSFER_CONCURRENCY=2)
    def test_user_session_allows_configured_concurrent_transfer_leases(self):
        from core.upload_execution import reserve_session_for_attempt, CapacityUnavailable

        worker = WorkerRegistration.objects.create(host_identifier='session-host', process_identifier='worker')
        first = UploadAttempt.objects.create(upload_job=self.job, attempt_number=1, worker=worker)
        second = UploadAttempt.objects.create(upload_job=self.job, attempt_number=2, worker=worker)
        third = UploadAttempt.objects.create(upload_job=self.job, attempt_number=3, worker=worker)

        first_lease = reserve_session_for_attempt(first.pk, session_alias='primary')
        second_lease = reserve_session_for_attempt(second.pk, session_alias='primary')
        self.assertNotEqual(first_lease.slot_id, second_lease.slot_id)
        with self.assertRaises(CapacityUnavailable):
            reserve_session_for_attempt(third.pk, session_alias='primary')

    def test_fair_dispatch_credit_eventually_admits_larger_file(self):
        from core.upload_execution import create_attempt_and_outbox, select_fair_outbox_ids

        other_user = User.objects.create_user(username='large-owner', password='test-password')
        self.job.size_bytes = 5
        self.job.save(update_fields=['size_bytes'])
        large = UploadJob.objects.create(
            user=other_user, original_filename='large.bin', mime_type='application/octet-stream',
            size_bytes=25, staged_path='upload_staging/large.bin', channel=self.channel,
        )
        _one, small_outbox = create_attempt_and_outbox(self.job.pk)
        _two, large_outbox = create_attempt_and_outbox(large.pk)

        with patch('core.upload_execution.settings.UPLOAD_FAIR_QUANTUM_BYTES', 10), \
             patch('core.upload_execution.settings.UPLOAD_MIN_COST_BYTES', 1):
            first = select_fair_outbox_ids(limit=2)
            small_outbox.state = DispatchOutbox.STATE_PUBLISHED
            small_outbox.save(update_fields=['state'])
            second = select_fair_outbox_ids(limit=2)
            third = select_fair_outbox_ids(limit=2)

        self.assertEqual(first, [small_outbox.pk])
        self.assertEqual(second, [])
        self.assertEqual(third, [large_outbox.pk])

    def test_aged_upload_receives_one_bounded_scheduling_turn(self):
        from core.upload_execution import create_attempt_and_outbox, select_fair_outbox_ids

        self.job.size_bytes = 100
        self.job.created_at = timezone.now() - timedelta(seconds=120)
        self.job.save(update_fields=['size_bytes', 'created_at'])
        _attempt, outbox = create_attempt_and_outbox(self.job.pk)

        with patch('core.upload_execution.settings.UPLOAD_FAIR_QUANTUM_BYTES', 1), \
             patch('core.upload_execution.settings.UPLOAD_MIN_COST_BYTES', 1), \
             patch('core.upload_execution.settings.UPLOAD_AGING_SECONDS', 60):
            selected = select_fair_outbox_ids(limit=1)

        account = SchedulingAccount.objects.get(account_key=f'user:{self.user.pk}')
        self.assertEqual(selected, [outbox.pk])
        self.assertIsNotNone(account.aging_reservation_until)

    def test_reconciled_provider_receipt_completes_unknown_attempt(self):
        from core.upload_execution import confirm_reconciled_attempt

        attempt = UploadAttempt.objects.create(
            upload_job=self.job, attempt_number=1, outcome=UploadAttempt.OUTCOME_UNKNOWN,
        )
        self.job.current_attempt = attempt
        self.job.phase = UploadJob.PHASE_RECONCILING
        self.job.save(update_fields=['current_attempt', 'phase'])

        confirm_reconciled_attempt(attempt.pk, {'file_id': 'recovered-file', 'message_id': 42, 'transport': 'lookup'})

        self.job.refresh_from_db()
        self.assertEqual(self.job.phase, UploadJob.PHASE_COMPLETED)
        self.assertEqual(self.job.stored_file.file_id, 'recovered-file')

    def test_attempt_lease_renewal_extends_active_transfer_ownership(self):
        from core.upload_execution import reserve_session_for_attempt, renew_attempt_leases

        worker = WorkerRegistration.objects.create(host_identifier='renew', process_identifier='worker')
        attempt = UploadAttempt.objects.create(upload_job=self.job, attempt_number=1, worker=worker)
        lease = reserve_session_for_attempt(attempt.pk)
        previous_expiry = lease.expires_at

        with patch('core.upload_execution.timezone.now', return_value=timezone.now() + timedelta(seconds=1)):
            self.assertEqual(renew_attempt_leases(attempt.pk), 1)

        lease.refresh_from_db()
        self.assertGreater(lease.expires_at, previous_expiry)

    def test_provider_contention_leaves_attempt_queued_without_leases(self):
        from core.upload_execution import CapacityUnavailable, claim_attempt, create_attempt_and_outbox

        attempt, _ = create_attempt_and_outbox(self.job.pk)
        worker = WorkerRegistration.objects.create(host_identifier='contention', process_identifier='worker')
        with self.assertRaises(CapacityUnavailable):
            claim_attempt(self.job.pk, attempt.pk, worker=worker)
        self.job.refresh_from_db()
        self.assertEqual(self.job.phase, UploadJob.PHASE_QUEUED)
        self.assertFalse(ResourceLease.objects.filter(upload_attempt=attempt).exists())

    def test_pre_send_worker_expiry_releases_capacity_and_fences_old_worker(self):
        from core.upload_execution import (
            StaleUploadState, claim_attempt, create_attempt_and_outbox, record_send_intent,
            release_expired_leases,
        )
        Bot.objects.create(name='lease-bot', username='lease-bot', token='test-token')
        attempt, _ = create_attempt_and_outbox(self.job.pk)
        worker = WorkerRegistration.objects.create(host_identifier='expired', process_identifier='worker')
        claim = claim_attempt(self.job.pk, attempt.pk, worker=worker)
        ResourceLease.objects.filter(upload_attempt=attempt).update(expires_at=timezone.now())
        self.assertGreater(release_expired_leases(), 0)
        self.job.refresh_from_db()
        self.assertEqual(self.job.phase, UploadJob.PHASE_RETRY_WAIT)
        self.assertFalse(ResourceSlot.objects.filter(state=ResourceSlot.STATE_QUARANTINED).exists())
        with self.assertRaises(StaleUploadState):
            record_send_intent(claim)
