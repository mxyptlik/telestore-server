import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory, TestCase, override_settings

from core.models import BackupRun
from operations.backup_views import backups


class OwnerBackupTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user('backup-owner', is_superuser=True)
        self.factory = RequestFactory()

    def request(self, method='get', user=None, csrf=True):
        request = getattr(self.factory, method)('/api/v1/ops/backups/')
        request.user = user if user is not None else self.owner
        request._dont_enforce_csrf_checks = csrf
        return backups(request)

    def test_requires_active_owner_session(self):
        self.assertEqual(self.request(user=AnonymousUser()).status_code, 401)
        staff = get_user_model().objects.create_user('backup-staff', is_staff=True)
        self.assertEqual(self.request(user=staff).status_code, 403)
        self.owner.is_active = False
        self.assertEqual(self.request().status_code, 403)

    def test_history_is_bounded_and_sanitized(self):
        for _ in range(22):
            BackupRun.objects.create(status='success', error='secret provider hostname', scope={'user_id': 99})
        response = self.request()
        payload = json.loads(response.content)
        self.assertEqual(len(payload['runs']), 20)
        self.assertNotIn('secret provider', response.content.decode())
        self.assertNotIn('scope', response.content.decode())
        self.assertEqual(payload['runs'][0]['needs_attention'], True)

    @patch('core.tasks.run_replica_backup.delay')
    def test_explicit_post_queues_existing_task(self, delay):
        self.assertEqual(self.request().status_code, 200)
        delay.assert_not_called()
        response = self.request('post')
        self.assertEqual(response.status_code, 202)
        delay.assert_called_once_with(str(BackupRun.objects.get().pk))

    @patch('core.tasks.run_replica_backup.delay')
    def test_csrf_required_for_post(self, delay):
        self.assertEqual(self.request('post', csrf=False).status_code, 403)
        delay.assert_not_called()

    @patch('core.tasks.run_replica_backup.delay')
    def test_active_run_blocks_duplicate(self, delay):
        for status in ('pending', 'processing'):
            BackupRun.objects.all().delete()
            BackupRun.objects.create(status=status)
            self.assertEqual(self.request('post').status_code, 409)
            self.assertEqual(BackupRun.objects.count(), 1)
        delay.assert_not_called()

    @override_settings(FEATURE_FLAGS={'backup_jobs': False})
    @patch('core.tasks.run_replica_backup.delay')
    def test_disabled_still_lists_history_without_queueing(self, delay):
        self.assertEqual(json.loads(self.request().content)['enabled'], False)
        self.assertEqual(self.request('post').status_code, 403)
        delay.assert_not_called()

    @patch('core.tasks.run_replica_backup.delay', side_effect=RuntimeError('secret broker URL'))
    def test_uncertain_delivery_stays_pending_and_blocks_retry(self, delay):
        response = self.request('post')
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('secret broker', response.content.decode())
        self.assertEqual(BackupRun.objects.get().status, 'pending')
        self.assertEqual(self.request('post').status_code, 409)
        delay.assert_called_once()

    def test_unsupported_method_is_rejected(self):
        response = self.request('delete')
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response['Allow'], 'GET, POST')
