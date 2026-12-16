import json
from datetime import timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase, RequestFactory
from django.http import JsonResponse
from django.urls import resolve
from django.utils import timezone
from core.models import TelegramChannel, StoredFile, UploadJob, APIKey, OperationalAlert
from operations.models import PlatformEvent, AccountActivity, CollectionCoverage, RequestMinute
from operations.middleware import PlatformMetricsMiddleware
from operations.events import record_upload_completion


class OperationsTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user('owner', is_superuser=True, is_staff=True)
        self.user = User.objects.create_user('customer', email='customer@example.test')
        self.staff = User.objects.create_user('staff', is_staff=True)
        self.channel = TelegramChannel.objects.create(name='test', chat_id='-1001234')
        CollectionCoverage.objects.update_or_create(name='platform', defaults={'started_at': timezone.now() - timedelta(days=31)})

    def file(self):
        return StoredFile.objects.create(file_id='provider-file', uploader=self.user, channel=self.channel,
                original_filename='file.txt', mime_type='text/plain', size_bytes=40)

    def job(self, file=None):
        return UploadJob.objects.create(user=self.user, channel=self.channel,
            original_filename='file.txt', mime_type='text/plain', size_bytes=40, staged_path='local',
            status='success' if file else 'pending', stored_file=file)

    def get(self, path='analytics/overview/', **kwargs):
        self.client.force_login(self.owner)
        return self.client.get('/api/v1/ops/' + path, kwargs)

    def test_all_endpoints_require_active_superuser(self):
        for endpoint in ('analytics/overview/', 'analytics/timeseries/', 'users/', 'uploads/summary/', 'services/', 'incidents/', 'audit/'):
            self.client.logout()
            self.assertEqual(self.client.get('/api/v1/ops/' + endpoint).status_code, 401)
            for user in (self.user, self.staff):
                self.client.force_login(user)
                self.assertEqual(self.client.get('/api/v1/ops/' + endpoint).status_code, 403)
            self.assertEqual(self.get(endpoint).status_code, 200)

    def test_signup_inventory_and_missing_sensors(self):
        self.file()
        CollectionCoverage.objects.filter(name='streams').delete()
        result = self.get().json()
        self.assertEqual(result['metrics']['accounts_total']['value'], 3)
        self.assertEqual(result['metrics']['customer_accounts']['value'], 1)
        self.assertEqual(result['metrics']['signups']['value'], 1)
        self.assertEqual(result['metrics']['stored_files']['value'], 1)
        self.assertEqual(result['metrics']['downloads']['value'], None)
        self.assertEqual(result['metrics']['downloads']['status'], 'not_collected')
        self.assertEqual(PlatformEvent.objects.filter(event_type='signup', account=self.user).count(), 1)

    def test_completion_dedup_and_inventory_deletion_are_distinct(self):
        file = self.file()
        job = self.job(file)
        job.save()
        record_upload_completion(job)
        self.assertEqual(PlatformEvent.objects.filter(event_type='upload_completed').count(), 1)
        # A separate logical operation can share provider identity.
        self.job(file)
        self.assertEqual(PlatformEvent.objects.filter(event_type='upload_completed').count(), 2)
        StoredFile.all_objects.filter(pk=file.pk).update(deleted_at=timezone.now())
        result = self.get().json()
        self.assertEqual(result['metrics']['stored_files']['value'], 0)
        self.assertEqual(result['metrics']['processed_files']['value'], 2)
        self.assertEqual(result['metrics']['processed_bytes']['value'], 80)

    def test_rolled_back_success_does_not_persist_event(self):
        from django.db import transaction
        file = self.file()
        try:
            with transaction.atomic():
                self.job(file)
                raise ValueError('rollback')
        except ValueError:
            pass
        self.assertEqual(PlatformEvent.objects.filter(event_type='upload_completed').count(), 0)

    def request(self, route, user=None, key=None):
        request = RequestFactory().get(route, HTTP_X_API_KEY=key or '')
        request.user = user or self.user
        request.resolver_match = resolve(route)
        return request

    def test_activity_distinct_real_cutoff_and_poll_exclusion(self):
        middleware = PlatformMetricsMiddleware(lambda request: JsonResponse({'files': []}))
        for _ in range(20):
            middleware(self.request('/files/uploaded/json/'))
        middleware(self.request('/files/upload/jobs/123/'))
        self.assertEqual(AccountActivity.objects.count(), 1)
        self.assertEqual(self.get().json()['metrics']['active_users_1d']['value'], 1)
        AccountActivity.objects.update(last_seen_at=timezone.now() - timedelta(days=1, seconds=1))
        middleware(self.request('/files/upload/jobs/123/'))
        self.assertEqual(self.get().json()['metrics']['active_users_1d']['value'], 0)
        self.assertEqual(self.get().json()['metrics']['active_users_7d']['value'], 1)

    def test_staff_admin_activity_excluded(self):
        middleware = PlatformMetricsMiddleware(lambda request: JsonResponse({'files': []}))
        middleware(self.request('/files/uploaded/json/', self.owner))
        middleware(self.request('/files/uploaded/json/', self.staff))
        self.assertFalse(AccountActivity.objects.exists())

    def test_sdk_maps_account_without_storing_key(self):
        from django.contrib.auth.models import AnonymousUser
        raw = 'sk-secret-for-test'
        APIKey.objects.create(user=self.user, key=raw)
        middleware = PlatformMetricsMiddleware(lambda request: JsonResponse({'files': []}))
        middleware(self.request('/files/list/', AnonymousUser(), raw))
        self.assertEqual(AccountActivity.objects.get(account=self.user).source, 'sdk')
        self.assertNotIn(raw, str(list(RequestMinute.objects.values())))

    def test_failed_request_and_health_do_not_count_activity(self):
        PlatformMetricsMiddleware(lambda request: JsonResponse({'error': 'bad'}, status=403))(self.request('/files/list/'))
        self.assertFalse(AccountActivity.objects.exists())

    def test_windows_and_metrics_are_allowlisted(self):
        self.assertEqual(self.get(days=999).status_code, 400)
        self.assertEqual(self.get('analytics/timeseries/', metric='raw_sql').status_code, 400)
        data = self.get('analytics/timeseries/', days=7).json()
        self.assertLessEqual(len(data['buckets']), 8)
        self.assertTrue(data['buckets'][-1]['partial'])

    def test_partial_coverage_and_empty_history(self):
        CollectionCoverage.objects.update(started_at=timezone.now())
        data = self.get().json()
        self.assertEqual(data['metrics']['processed_files']['status'], 'partial')
        CollectionCoverage.objects.all().delete()
        self.assertEqual(self.get().json()['metrics']['processed_files']['value'], None)

    def test_incidents_omit_raw_provider_details(self):
        OperationalAlert.objects.create(dedupe_key='test', alert_code='upload.failed', severity='critical',
            detail={'error': 'https://api.telegram.org/botSECRET/token'})
        payload = self.get('incidents/').content.decode()
        self.assertNotIn('SECRET', payload)
        self.assertIn('upload.failed', payload)

    def test_requests_capture_status_without_path_tokens(self):
        middleware = PlatformMetricsMiddleware(lambda request: JsonResponse({}, status=503))
        middleware(self.request('/files/download/secret-provider-id/'))
        row = RequestMinute.objects.get(route='download_file')
        self.assertEqual(row.status_family, 5)
        self.assertEqual(row.count, 1)
        self.assertNotIn('secret-provider-id', row.route)

    def test_telemetry_database_failure_preserves_response(self):
        from django.db import OperationalError
        with patch('operations.middleware.RequestMinute.objects.get_or_create', side_effect=OperationalError('missing table')):
            response = PlatformMetricsMiddleware(lambda request: JsonResponse({'ok': True}))(self.request('/files/list/'))
        self.assertEqual(response.status_code, 200)

    def test_user_pagination_and_search(self):
        data = self.get('users/', q='customer@example.test').json()
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['results'][0]['username'], 'customer')
        self.assertEqual(self.get('users/', page='oops').status_code, 400)

    def test_owner_endpoints_reject_commands(self):
        self.client.force_login(self.owner)
        response = self.client.post('/api/v1/ops/services/', {})
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response['Allow'], 'GET')

    def test_legacy_sync_response_dedup_and_linked_job(self):
        file = self.file()
        middleware = PlatformMetricsMiddleware(lambda request: JsonResponse({'status': 'success', 'file_id': file.file_id}))
        middleware(self.request('/files/upload/session/'))
        middleware(self.request('/files/upload/session/'))
        self.assertEqual(PlatformEvent.objects.filter(event_type='upload_completed').count(), 1)
        PlatformEvent.objects.filter(event_type='upload_completed').delete()
        self.job(file)
        middleware(self.request('/files/upload/session/'))
        self.assertEqual(PlatformEvent.objects.filter(event_type='upload_completed').count(), 1)

    def test_pre_migration_signal_failure_does_not_break_signup_or_job(self):
        from django.db import OperationalError
        with patch('operations.signals.PlatformEvent.objects.get_or_create', side_effect=OperationalError('missing table')):
            user = get_user_model().objects.create_user('during-migration')
            job = self.job(self.file())
        self.assertTrue(get_user_model().objects.filter(pk=user.pk).exists())
        self.assertEqual(UploadJob.objects.get(pk=job.pk).status, 'success')

    def test_retention_advances_only_request_coverage(self):
        from django.core.management import call_command
        now = timezone.now()
        RequestMinute.objects.create(minute=now - timedelta(days=100), route='test', status_family=2)
        RequestMinute.objects.create(minute=now, route='test', status_family=2)
        CollectionCoverage.objects.update_or_create(name='requests', defaults={'started_at': now - timedelta(days=120)})
        platform_start = CollectionCoverage.objects.get(name='platform').started_at
        call_command('prune_request_metrics', days=90, verbosity=0)
        self.assertEqual(RequestMinute.objects.count(), 1)
        self.assertEqual(CollectionCoverage.objects.get(name='platform').started_at, platform_start)
        self.assertGreater(CollectionCoverage.objects.get(name='requests').started_at, now - timedelta(days=91))


class OwnerCommandTests(TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from django.conf import settings
        from core.models import UploadAttempt
        self.owner = get_user_model().objects.create_user('owner-control', is_staff=True, is_superuser=True)
        self.user = get_user_model().objects.create_user('customer-control')
        self.staff = get_user_model().objects.create_user('staff-control', is_staff=True)
        channel = TelegramChannel.objects.create(name='control', chat_id='-100987')
        Path(settings.UPLOAD_STAGING_DIR).mkdir(parents=True, exist_ok=True)
        staged = tempfile.NamedTemporaryFile(dir=settings.UPLOAD_STAGING_DIR, delete=False)
        staged.write(b'x' * 40)
        staged.close()
        self.addCleanup(lambda: Path(staged.name).unlink(missing_ok=True))
        self.job = UploadJob.objects.create(user=self.user, channel=channel, original_filename='retry.txt',
            mime_type='text/plain', size_bytes=40, staged_path=staged.name, status='failed', phase='failed')
        self.attempt = UploadAttempt.objects.create(upload_job=self.job, attempt_number=1,
            outcome=UploadAttempt.OUTCOME_CONFIRMED_FAILURE, finished_at=timezone.now())
        self.job.current_attempt = self.attempt
        self.job.save(update_fields=['current_attempt'])
        self.client.force_login(self.owner)

    def post(self, route, payload):
        return self.client.post('/api/v1/ops/' + route, json.dumps(payload), content_type='application/json')

    def preview(self, version=None):
        return self.post('commands/retry/preview/', {'job_id': self.job.pk,
            'state_version': version or self.job.state_version, 'reason': 'Network problem resolved'})

    def execute(self, preview_id, key=None):
        import uuid
        return self.post('commands/retry/execute/', {'preview_id': preview_id, 'idempotency_key': key or str(uuid.uuid4())})

    def test_retry_requires_preview_then_queues_exactly_once_with_audit(self):
        import uuid
        from core.models import DispatchOutbox, UploadEvent
        from operations.models import CommandReceipt
        preview = self.preview()
        self.assertEqual(preview.status_code, 200)
        receipt_id = preview.json()['command']['id']
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'failed')
        key = str(uuid.uuid4())
        # No publication or provider I/O is attempted by the HTTP control.
        with patch('core.upload_execution.publish_outbox_entry', side_effect=AssertionError('must not publish in request')):
            first = self.execute(receipt_id, key)
            second = self.execute(receipt_id, key)
        self.assertEqual(first.status_code, 202)
        self.assertEqual(second.status_code, 202)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(DispatchOutbox.objects.filter(upload_job=self.job).count(), 1)
        self.assertEqual(self.job.attempts.count(), 2)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'pending')
        self.assertEqual(self.job.phase, 'queued')
        self.assertGreater(self.job.state_version, 1)
        self.assertEqual(CommandReceipt.objects.get(pk=receipt_id).reason, 'Network problem resolved')
        self.assertTrue(UploadEvent.objects.filter(upload_job=self.job, event_code='owner_retry_requested', actor_identifier=str(self.owner.pk)).exists())

    def test_owner_and_csrf_gates_on_both_command_endpoints(self):
        from django.test import Client
        for user in (self.user, self.staff):
            self.client.force_login(user)
            self.assertEqual(self.preview().status_code, 403)
            self.assertEqual(self.execute('00000000-0000-0000-0000-000000000000').status_code, 403)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        self.assertEqual(csrf_client.post('/api/v1/ops/commands/retry/preview/', '{}', content_type='application/json').status_code, 403)

    def test_unknown_outcome_and_missing_confirmation_are_ineligible(self):
        self.attempt.outcome = 'unknown'
        self.attempt.save(update_fields=['outcome'])
        self.assertEqual(self.preview().status_code, 409)
        self.attempt.outcome = 'pending'
        self.attempt.save(update_fields=['outcome'])
        self.assertEqual(self.preview().status_code, 409)

    def test_execute_rechecks_state_version_and_records_conflict(self):
        from operations.models import CommandReceipt
        receipt_id = self.preview().json()['command']['id']
        UploadJob.objects.filter(pk=self.job.pk).update(state_version=2)
        self.assertEqual(self.execute(receipt_id).status_code, 409)
        self.assertEqual(CommandReceipt.objects.get(pk=receipt_id).status, 'conflict')
        self.assertEqual(self.job.attempts.count(), 1)

    def test_execute_rechecks_outcome_even_without_version_change(self):
        receipt_id = self.preview().json()['command']['id']
        self.attempt.outcome = 'unknown'
        self.attempt.save(update_fields=['outcome'])
        self.assertEqual(self.execute(receipt_id).status_code, 409)
        self.assertEqual(self.job.attempts.count(), 1)

    def test_expired_preview_and_different_idempotency_payload_conflict(self):
        from operations.models import CommandReceipt
        receipt_id = self.preview().json()['command']['id']
        CommandReceipt.objects.filter(pk=receipt_id).update(created_at=timezone.now() - timedelta(minutes=6))
        self.assertEqual(self.execute(receipt_id).status_code, 409)
        self.assertEqual(self.preview(version=999).status_code, 409)

    def test_missing_staging_and_disabled_feature_cannot_retry(self):
        from pathlib import Path
        Path(self.job.staged_path).unlink()
        self.assertEqual(self.preview().status_code, 409)
        with self.settings(FEATURE_FLAGS={'upload_retry': False}):
            self.assertEqual(self.preview().status_code, 409)

    def test_heartbeat_only_records_actual_worker_queue_delivery(self):
        from operations.tasks import record_worker_heartbeat
        from operations.models import WorkerHeartbeat
        task = record_worker_heartbeat
        task.push_request(delivery_info={'routing_key': 'celery'}, hostname='worker@one', is_eager=False)
        try:
            result = task.run()
        finally:
            task.pop_request()
        self.assertEqual(result['status'], 'recorded')
        self.assertEqual(WorkerHeartbeat.objects.get(queue='celery').hostname, 'worker@one')
        task.push_request(delivery_info={'routing_key': 'fake-queue'}, hostname='worker@one', is_eager=False)
        try:
            self.assertEqual(task.run()['status'], 'not_recorded')
        finally:
            task.pop_request()
        task.push_request(delivery_info={'routing_key': 'celery'}, hostname='worker@one', is_eager=True)
        try:
            self.assertEqual(task.run()['status'], 'not_recorded')
        finally:
            task.pop_request()
        response = self.client.get('/api/v1/ops/services/').json()
        pulse = next(service for service in response['services'] if service['name'] == 'Queue · celery')
        self.assertEqual(pulse['status'], 'healthy')

    def test_active_or_quarantined_lease_blocks_retry(self):
        from core.models import ResourceSlot, ResourceLease
        slot = ResourceSlot.objects.create(resource_type='worker', resource_identifier='test', slot_number=1)
        lease = ResourceLease.objects.create(slot=slot, upload_attempt=self.attempt,
            expires_at=timezone.now() + timedelta(seconds=60), state='active')
        self.assertEqual(self.preview().status_code, 409)
        lease.state = 'quarantined'
        lease.save(update_fields=['state'])
        self.assertEqual(self.preview().status_code, 409)

    def test_preview_cannot_be_executed_by_another_superuser(self):
        receipt_id = self.preview().json()['command']['id']
        other = get_user_model().objects.create_user('other-owner', is_staff=True, is_superuser=True)
        self.client.force_login(other)
        self.assertEqual(self.execute(receipt_id).status_code, 404)
        self.assertEqual(self.job.attempts.count(), 1)

    def test_read_controls_and_receipts_reject_customer_or_staff(self):
        receipt_id = self.preview().json()['command']['id']
        self.assertEqual(self.client.get(f'/api/v1/ops/commands/{receipt_id}/').status_code, 200)
        for user in (self.user, self.staff):
            self.client.force_login(user)
            self.assertEqual(self.client.get('/api/v1/ops/uploads/failed/').status_code, 403)
            self.assertEqual(self.client.get(f'/api/v1/ops/commands/{receipt_id}/').status_code, 403)
