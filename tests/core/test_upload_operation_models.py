from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core.models import (
    Bot,
    BotChannelHealth,
    DispatchOutbox,
    ResourceLease,
    ResourceSlot,
    SchedulingAccount,
    StagedObject,
    StoredFile,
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

    @override_settings(UPLOAD_STAGING_BACKEND='s3', UPLOAD_STAGING_DOMAIN='local',
                       UPLOAD_STAGING_S3_BUCKET='test-bucket', UPLOAD_RETRY_DELAYS_SECONDS=[5],
                       UPLOAD_RETRY_JITTER_RATIO=0)
    @patch('core.tasks.start_attempt_heartbeat', return_value=None)
    @patch('core.tasks.upload_file_with_bot_pool')
    @patch('core.staging.materialize_for_transfer')
    def test_temporary_staging_outage_retries_to_its_configured_limit(self, materialize, send, heartbeat):
        from core.staging import StagingUnavailableError
        from core.tasks import upload_bot_file_task
        from core.upload_execution import create_attempt_and_outbox

        Bot.objects.create(name='worker-bot', username='worker-bot', token='fixture:token')
        self.job.staged_object = StagedObject.objects.create(
            upload_job=self.job, backend_kind='s3', backend_alias='s3', object_key='fixture.ready',
            storage_domain='local', expected_size_bytes=123, actual_size_bytes=123,
        )
        self.job.save(update_fields=['staged_object'])
        materialize.side_effect = StagingUnavailableError('temporary outage')

        for phase in (UploadJob.PHASE_RETRY_WAIT, UploadJob.PHASE_FAILED):
            attempt, _ = create_attempt_and_outbox(self.job.pk)
            with self.assertRaises(StagingUnavailableError):
                upload_bot_file_task.run(self.job.pk)
            self.job.refresh_from_db()
            self.assertEqual(self.job.phase, phase)
            attempt.refresh_from_db()
            self.assertIsNone(attempt.send_intent_at)
            self.assertFalse(ResourceLease.objects.filter(upload_attempt=attempt, state=ResourceLease.STATE_ACTIVE).exists())
        send.assert_not_called()

    @override_settings(UPLOAD_STAGING_BACKEND='s3', UPLOAD_STAGING_DOMAIN='local',
                       UPLOAD_STAGING_S3_BUCKET='test-bucket', UPLOAD_RETRY_DELAYS_SECONDS=[5],
                       UPLOAD_RETRY_JITTER_RATIO=0)
    @patch('core.tasks.start_attempt_heartbeat', return_value=None)
    @patch('core.tasks.upload_file_with_bot_pool')
    @patch('core.staging.materialize_for_transfer')
    def test_worker_disk_pressure_releases_capacity_and_retains_retry_source(self, materialize, send, heartbeat):
        from core.staging import StagingCapacityError
        from core.tasks import upload_bot_file_task
        from core.upload_execution import create_attempt_and_outbox

        Bot.objects.create(name='worker-bot', username='worker-bot', token='fixture:token')
        staged = StagedObject.objects.create(
            upload_job=self.job, backend_kind='s3', backend_alias='s3', object_key='fixture.ready',
            storage_domain='local', expected_size_bytes=123, actual_size_bytes=123,
            state=StagedObject.STATE_READY,
        )
        self.job.staged_object = staged
        self.job.save(update_fields=['staged_object'])
        materialize.side_effect = StagingCapacityError('disk is full')
        attempt, _ = create_attempt_and_outbox(self.job.pk)

        with self.assertRaises(StagingCapacityError):
            upload_bot_file_task.run(self.job.pk)

        self.job.refresh_from_db()
        attempt.refresh_from_db()
        staged.refresh_from_db()
        self.assertEqual(self.job.phase, UploadJob.PHASE_RETRY_WAIT)
        self.assertEqual(self.job.reason_code, 'staging_capacity_unavailable')
        self.assertEqual(staged.state, StagedObject.STATE_READY)
        self.assertTrue(attempt.retry_eligible)
        self.assertIsNone(attempt.send_intent_at)
        self.assertFalse(ResourceLease.objects.filter(upload_attempt=attempt, state=ResourceLease.STATE_ACTIVE).exists())
        send.assert_not_called()

    @override_settings(UPLOAD_STAGING_BACKEND='s3', UPLOAD_STAGING_DOMAIN='current-domain')
    @patch('core.staging.get_staging_backend')
    def test_cleanup_scopes_remote_deletion_and_accepts_an_already_removed_object(self, get_backend):
        from core.staging import StagingNotFoundError
        from core.tasks import cleanup_completed_upload_staging

        self.job.stored_file = StoredFile.objects.create(
            file_id='provider-file', message_id=8, uploader=self.user, channel=self.channel, size_bytes=123,
        )
        self.job.status = UploadJob.STATUS_SUCCESS
        self.job.save(update_fields=['stored_file', 'status'])
        for key, backend, domain in (
            ('owned.ready', 's3', 'current-domain'),
            ('other-domain.ready', 's3', 'other-domain'),
            ('other-backend.ready', 'filesystem', 'current-domain'),
        ):
            StagedObject.objects.create(
                upload_job=self.job, backend_kind=backend, backend_alias=backend, object_key=key,
                storage_domain=domain, state=StagedObject.STATE_CLEANUP_PENDING, expected_size_bytes=123,
            )
        get_backend.return_value.delete.side_effect = StagingNotFoundError('already removed')

        self.assertEqual(cleanup_completed_upload_staging(), {'cleaned': 1, 'delayed': 0})
        get_backend.return_value.delete.assert_called_once_with('owned.ready')
        self.assertEqual(StagedObject.objects.filter(state=StagedObject.STATE_CLEANUP_PENDING).count(), 2)

    @override_settings(UPLOAD_STAGING_BACKEND='s3', UPLOAD_STAGING_DOMAIN='other-domain')
    @patch('core.tasks.start_attempt_heartbeat', return_value=None)
    @patch('core.tasks.upload_file_with_bot_pool')
    @patch('core.staging.get_staging_backend')
    def test_worker_and_retry_reject_a_foreign_staging_domain(self, get_backend, send, heartbeat):
        from core.staging import StagingConfigurationError
        from core.tasks import upload_bot_file_task
        from core.upload_execution import create_attempt_and_outbox
        from files.views import retained_staging_exists

        Bot.objects.create(name='worker-bot', username='worker-bot', token='fixture:token')
        self.job.staged_object = StagedObject.objects.create(
            upload_job=self.job, backend_kind='s3', backend_alias='s3', object_key='origin.ready',
            storage_domain='origin-domain', expected_size_bytes=123,
        )
        self.job.save(update_fields=['staged_object'])
        create_attempt_and_outbox(self.job.pk)

        with self.assertRaises(StagingConfigurationError):
            retained_staging_exists(self.job)
        with self.assertRaises(StagingConfigurationError):
            upload_bot_file_task.run(self.job.pk)
        self.job.refresh_from_db()
        self.assertEqual(self.job.reason_code, 'staging_configuration_mismatch')
        self.assertIsNone(self.job.current_attempt.send_intent_at)
        get_backend.assert_not_called()
        send.assert_not_called()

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

        attempt, receipt = self._unknown_attempt()
        confirm_reconciled_attempt(attempt.pk, receipt)

        self.job.refresh_from_db()
        self.assertEqual(self.job.phase, UploadJob.PHASE_COMPLETED)
        self.assertEqual(self.job.stored_file.file_id, 'recovered-file')
        self.assertTrue(self.job.stored_file.is_large_file)
        self.assertIsNone(self.job.stored_file.bot_id)

    def _unknown_attempt(self):
        attempt = UploadAttempt.objects.create(
            upload_job=self.job, attempt_number=1, outcome=UploadAttempt.OUTCOME_UNKNOWN,
            send_intent_at=timezone.now(), channel=self.channel,
        )
        self.job.current_attempt = attempt
        self.job.phase = UploadJob.PHASE_RECONCILING
        self.job.save(update_fields=['current_attempt', 'phase'])
        return attempt, {
            'file_id': 'recovered-file', 'message_id': 42, 'transport': 'user_client_reconciled',
            'operation_id': str(attempt.operation_id), 'size_bytes': self.job.size_bytes,
        }

    def test_recovery_requires_matching_receipt_evidence_and_owner(self):
        from core.upload_execution import confirm_reconciled_attempt, InvalidUploadTransition

        attempt, receipt = self._unknown_attempt()
        for wrong_evidence in ({'size_bytes': self.job.size_bytes + 1}, {'operation_id': 'different'}):
            with self.subTest(wrong_evidence=wrong_evidence), self.assertRaises(InvalidUploadTransition):
                confirm_reconciled_attempt(attempt.pk, {**receipt, **wrong_evidence})
        self.assertFalse(StoredFile.objects.exists())

        owner = User.objects.create_user(username='another-owner')
        file = StoredFile.objects.create(
            file_id=receipt['file_id'], message_id=receipt['message_id'], channel=self.channel,
            uploader=owner, original_filename='existing.pdf', size_bytes=self.job.size_bytes,
        )
        with self.assertRaisesMessage(InvalidUploadTransition, 'conflicts with an existing record'):
            confirm_reconciled_attempt(attempt.pk, receipt)
        self.job.refresh_from_db()
        self.assertIsNone(self.job.stored_file_id)
        file.refresh_from_db()
        self.assertEqual(file.uploader_id, owner.pk)

    @patch('core.management.commands.reconcile_upload_receipt.find_message_by_operation_token')
    def test_operator_reconciles_a_held_upload_only_when_telegram_proves_delivery(self, lookup):
        attempt, receipt = self._unknown_attempt()
        self.job.phase = UploadJob.PHASE_REVIEW_REQUIRED
        self.job.save(update_fields=['phase'])
        lookup.return_value = None
        with self.assertRaisesMessage(CommandError, 'The upload remains on hold.'):
            call_command('reconcile_upload_receipt', self.job.pk)
        self.assertFalse(StoredFile.objects.exists())
        self.job.refresh_from_db()
        self.assertEqual(self.job.phase, UploadJob.PHASE_REVIEW_REQUIRED)

        lookup.return_value = receipt
        call_command('reconcile_upload_receipt', self.job.pk, history_limit=200, stdout=StringIO())
        lookup.assert_called_with(self.channel.chat_id, str(attempt.operation_id), limit=200)
        self.job.refresh_from_db()
        self.assertEqual(self.job.phase, UploadJob.PHASE_COMPLETED)

    def test_recovery_reuses_existing_bot_record_for_the_same_provider_message(self):
        from core.upload_execution import confirm_reconciled_attempt

        attempt, receipt = self._unknown_attempt()
        bot = Bot.objects.create(name='original-bot', username='original-bot', token='original:token')
        existing_file = StoredFile.objects.create(
            file_id='existing-bot-id', message_id=receipt['message_id'], channel=self.channel,
            uploader=self.user, original_filename='report.pdf', size_bytes=self.job.size_bytes, bot=bot,
        )

        job = confirm_reconciled_attempt(attempt.pk, receipt)

        self.assertEqual(job.stored_file_id, existing_file.pk)
        self.assertEqual(job.stored_file.bot_id, bot.pk)
        self.assertEqual(StoredFile.objects.count(), 1)

    @patch('core.telegram_utils.find_message_by_operation_token', side_effect=TimeoutError)
    def test_automatic_reconciliation_stops_a_batch_when_the_provider_times_out(self, lookup):
        from core.tasks import reconcile_unknown_upload_outcomes

        self._unknown_attempt()
        other = UploadJob.objects.create(
            user=self.user, channel=self.channel, original_filename='other.pdf', size_bytes=10,
            phase=UploadJob.PHASE_RECONCILING,
        )
        other.current_attempt = UploadAttempt.objects.create(
            upload_job=other, channel=self.channel, attempt_number=1,
            outcome=UploadAttempt.OUTCOME_UNKNOWN, send_intent_at=timezone.now(),
        )
        other.save(update_fields=['current_attempt'])

        self.assertEqual(reconcile_unknown_upload_outcomes(), {'resolved': 0, 'review_required': 0})
        lookup.assert_called_once()
        self.assertGreater(lookup.call_args.kwargs['timeout'], 0)
        self.assertLessEqual(lookup.call_args.kwargs['timeout'], 12)
        self.assertFalse(StoredFile.objects.exists())

    @patch('core.tasks.start_attempt_heartbeat')
    @patch('core.tasks.upload_file_with_bot_pool')
    def test_fenced_worker_cannot_publish_a_second_file_after_late_provider_reply(self, send, heartbeat):
        from core.tasks import upload_bot_file_task
        from core.upload_execution import (
            create_attempt_and_outbox, confirm_reconciled_attempt, release_expired_leases,
        )

        bot = Bot.objects.create(name='worker-bot', username='worker-bot', token='fixture:token')
        heartbeat.return_value = None
        attempt, _ = create_attempt_and_outbox(self.job.pk)

        def receive_late_reply(*args, **kwargs):
            release_expired_leases(now=timezone.now() + timedelta(hours=1))
            confirm_reconciled_attempt(attempt.pk, {
                'file_id': 'provider-document', 'message_id': 42, 'transport': 'user_client_reconciled',
                'operation_id': str(attempt.operation_id), 'size_bytes': self.job.size_bytes,
            })
            return 'bot-document', 42, bot

        send.side_effect = receive_late_reply
        result = upload_bot_file_task.run(self.job.pk)
        self.assertEqual(result['status'], 'ignored')
        self.job.refresh_from_db()
        self.assertEqual(self.job.phase, UploadJob.PHASE_COMPLETED)
        self.assertEqual(self.job.stored_file.file_id, 'provider-document')
        self.assertEqual(list(StoredFile.objects.values_list('file_id', flat=True)), ['provider-document'])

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


class LargeUploadSendBoundaryTests(TransactionTestCase):
    @override_settings(BOT_UPLOAD_MAX_SIZE=1, UPLOAD_RETRY_DELAYS_SECONDS=[5], UPLOAD_RETRY_JITTER_RATIO=0)
    @patch('core.tasks.start_attempt_heartbeat', return_value=None)
    @patch('core.tasks.upload_file_via_owned_session_async')
    def test_preparation_failure_retries_but_lost_post_reply_reconciles(self, upload, heartbeat):
        from core.tasks import upload_large_file_task
        from core.upload_execution import create_attempt_and_outbox

        user = User.objects.create_user(username='upload-send-boundary')
        channel = TelegramChannel.objects.create(name='private upload fixture', chat_id='-1009002')

        def interrupted_transfer(post_intent):
            async def transfer(*args, before_publish, **kwargs):
                if post_intent:
                    await before_publish()
                raise ConnectionError('simulated provider transport loss')

            return transfer

        with TemporaryDirectory() as directory:
            path = Path(directory) / 'file.bin'
            path.write_bytes(b'staged fixture')
            for after_publish, expected_phase in (
                (False, UploadJob.PHASE_RETRY_WAIT),
                (True, UploadJob.PHASE_RECONCILING),
            ):
                with self.subTest(after_publish=after_publish):
                    job = UploadJob.objects.create(
                        user=user, channel=channel, original_filename=path.name, size_bytes=path.stat().st_size,
                        mime_type='application/octet-stream', staged_path=str(path),
                    )
                    attempt, _ = create_attempt_and_outbox(job.pk)
                    upload.side_effect = interrupted_transfer(after_publish)
                    with self.assertRaises(ConnectionError):
                        upload_large_file_task.run(job.pk)
                    job.refresh_from_db()
                    attempt.refresh_from_db()
                    self.assertEqual(job.phase, expected_phase)
                    self.assertEqual(attempt.send_intent_at is not None, after_publish)
                    self.assertEqual(path.read_bytes(), b'staged fixture')
                    self.assertIsNone(job.stored_file_id)


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL row locks')
class ConcurrentReconciliationTests(TransactionTestCase):
    def test_two_receipt_lookups_can_complete_one_attempt_only_once(self):
        from core.upload_execution import confirm_reconciled_attempt, StaleUploadState

        owner = User.objects.create_user(username='concurrent-recovery')
        channel = TelegramChannel.objects.create(name='recovery-channel', chat_id='-1009001')
        job = UploadJob.objects.create(
            user=owner, channel=channel, original_filename='report.pdf', size_bytes=123,
            phase=UploadJob.PHASE_RECONCILING, status=UploadJob.STATUS_PROCESSING,
        )
        attempt = UploadAttempt.objects.create(
            upload_job=job, channel=channel, attempt_number=1,
            outcome=UploadAttempt.OUTCOME_UNKNOWN, send_intent_at=timezone.now(),
        )
        job.current_attempt = attempt
        job.save(update_fields=['current_attempt'])
        receipt = {
            'file_id': 'same-document', 'message_id': 42, 'transport': 'user_client_reconciled',
            'operation_id': str(attempt.operation_id), 'size_bytes': job.size_bytes,
        }
        start = Barrier(2)

        def settle():
            try:
                start.wait(timeout=5)
                return confirm_reconciled_attempt(attempt.pk, receipt).stored_file_id
            except StaleUploadState:
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(settle), pool.submit(settle)
            results = [first.result(timeout=15), second.result(timeout=15)]

        job.refresh_from_db()
        self.assertEqual(job.phase, UploadJob.PHASE_COMPLETED)
        self.assertCountEqual(results, [None, job.stored_file_id])
        self.assertEqual(StoredFile.objects.count(), 1)
        self.assertEqual(job.events.filter(event_code='attempt_confirmed_success').count(), 1)
