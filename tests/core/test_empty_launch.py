from datetime import timedelta
from io import StringIO
from ssl import SSLCertVerificationError
from unittest import skipUnless
from unittest.mock import Mock, call, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from core.management.commands.check_empty_launch import Command
from core.models import User
from operations.models import WorkerHeartbeat


@override_settings(
    DEBUG=False,
    SECURE_SSL_REDIRECT=True,
    SESSION_COOKIE_SECURE=True,
    CSRF_COOKIE_SECURE=True,
    FEATURE_FLAGS={'signup': False, 'google_login': False},
    UPLOAD_DIRECT_ENABLED=False,
)
class EmptyLaunchTests(TestCase):
    def test_open_registration_and_direct_uploads_fail_preflight(self):
        with self.settings(FEATURE_FLAGS={'signup': True, 'google_login': True}, UPLOAD_DIRECT_ENABLED=True):
            with self.assertRaises(CommandError) as error:
                call_command('check_empty_launch')
        self.assertIn('FEATURE_SIGNUP=False and FEATURE_GOOGLE_LOGIN=False', str(error.exception))
        self.assertIn('UPLOAD_DIRECT_ENABLED=False', str(error.exception))

    def test_insecure_cookies_fail_preflight(self):
        with self.settings(SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False):
            with self.assertRaisesMessage(CommandError, 'Enable secure session and CSRF cookies.'):
                call_command('check_empty_launch')

    @skipUnless(connection.vendor == 'sqlite', 'Requires SQLite')
    def test_local_sqlite_cannot_pass_as_hosted_postgresql(self):
        with self.assertRaisesMessage(CommandError, 'Configure PostgreSQL as the default database.'):
            call_command('check_empty_launch')

    @skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL')
    def test_migrated_empty_database_passes_then_refuses_existing_accounts(self):
        output = StringIO()
        call_command('check_empty_launch', stdout=output)
        self.assertIn('zero user accounts', output.getvalue())
        with self.assertRaisesMessage(CommandError, 'Supply an HTTPS origin'):
            call_command('check_empty_launch', origin='')

        User.objects.create_user(username='existing-owner')
        with self.assertRaisesMessage(CommandError, 'already contains user accounts'):
            call_command('check_empty_launch')
        self.assertEqual(User.objects.count(), 1)

    @skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL')
    def test_pending_migrations_fail_preflight(self):
        with patch('core.management.commands.check_empty_launch.MigrationExecutor.migration_plan',
                   return_value=[('pending', False)]):
            with self.assertRaisesMessage(CommandError, 'Apply the pending migrations'):
                call_command('check_empty_launch')


@patch('core.management.commands.check_empty_launch.HTTPSConnection')
@override_settings(ALLOWED_HOSTS=['files.example.com'])
class PublicOriginTests(SimpleTestCase):
    def test_live_and_ready_probes_use_the_explicit_https_origin(self, connection):
        https = connection.return_value
        https.getresponse.side_effect = [self.probe(), self.probe(body=b'{"status":"ready"}')]
        output = StringIO()

        Command(stdout=output).check_public_probes('https://files.example.com:8443/')

        self.assertEqual(connection.call_args_list, [call('files.example.com', 8443, timeout=10)] * 2)
        self.assertEqual(https.request.call_args_list, [call('GET', '/healthz/'), call('GET', '/readyz/')])
        self.assertEqual(https.close.call_count, 2)
        self.assertIn('Public HTTPS liveness and readiness verified.', output.getvalue())

    def test_invalid_origin_never_sends_a_request(self, connection):
        for origin in ('http://files.example.com', 'https://user:pass@files.example.com',
                       'https://files.example.com/path', 'https://files.example.com?x=1',
                       'https://files.example.com#diagnosis', 'https://files.example.com:99999'):
            with self.subTest(origin=origin), self.assertRaisesMessage(CommandError, 'Supply an HTTPS origin'):
                Command().check_public_probes(origin)
        connection.assert_not_called()

    def test_unconfigured_hostname_never_sends_a_request(self, connection):
        with self.assertRaisesMessage(CommandError, 'Include the public origin hostname in ALLOWED_HOSTS.'):
            Command().check_public_probes('https://other.example.com')
        connection.assert_not_called()

    def test_rejects_redirects_cacheable_probes_and_invalid_bodies(self, connection):
        https = connection.return_value
        https.getresponse.side_effect = [
            self.probe(status=302), self.probe(cache_control='public'),
            self.probe(body=b'{"status":"standby"}'), self.probe(body=b'x' * 513),
        ]
        for error in ('HTTP 302', 'Cache-Control: no-store', 'unexpected response', 'unexpected response'):
            with self.subTest(error=error), self.assertRaisesMessage(CommandError, error):
                Command().check_public_probes('https://files.example.com')
        self.assertEqual(https.request.call_args_list, [call('GET', '/healthz/')] * 4)
        self.assertEqual(https.close.call_count, 4)

    def test_ready_endpoint_must_return_200_even_if_liveness_passes(self, connection):
        connection.return_value.getresponse.side_effect = [self.probe(), self.probe(status=503)]
        with self.assertRaisesMessage(CommandError, '/readyz/ returned HTTP 503'):
            Command().check_public_probes('https://files.example.com')

    def test_tls_errors_fail_closed(self, connection):
        connection.return_value.request.side_effect = SSLCertVerificationError('certificate mismatch details')
        with self.assertRaisesMessage(CommandError, 'Could not reach public probe /healthz/ over trusted HTTPS.'):
            Command().check_public_probes('https://files.example.com')
        connection.return_value.close.assert_called_once()

    @staticmethod
    def probe(status=200, cache_control='max-age=0, no-store', body=b'{"status":"alive"}'):
        response = Mock(status=status)
        response.getheader.return_value = cache_control
        response.read.return_value = body
        return response


@override_settings(CELERY_TASK_DEFAULT_QUEUE='regular', TELEGRAM_SESSION_QUEUE='transfer')
class LaunchWorkerQueueTests(TestCase):
    def test_previous_and_future_heartbeats_cannot_pass_the_check(self):
        now = timezone.now()
        WorkerHeartbeat.objects.create(queue='regular', hostname='old', observed_at=now - timedelta(seconds=1))
        WorkerHeartbeat.objects.create(queue='transfer', hostname='future', observed_at=now + timedelta(hours=1))
        with patch('core.management.commands.check_empty_launch.timezone.now', return_value=now), patch(
            'core.management.commands.check_empty_launch.monotonic', side_effect=[0, 75],
        ), self.assertRaisesMessage(CommandError, 'No new Beat heartbeats from: regular, transfer.'):
            Command().check_worker_queues()

    def test_check_waits_for_both_configured_queues(self):
        start = timezone.now()
        later = start + timedelta(seconds=1)
        WorkerHeartbeat.objects.create(queue='regular', hostname='fixture', observed_at=later)

        def deliver_remaining_queue(delay):
            self.assertEqual(delay, 2)
            WorkerHeartbeat.objects.create(queue='transfer', hostname='fixture', observed_at=later)

        output = StringIO()
        with patch('core.management.commands.check_empty_launch.timezone.now', side_effect=[start, later, later]), patch(
            'core.management.commands.check_empty_launch.monotonic', side_effect=[0, 1],
        ), patch('core.management.commands.check_empty_launch.sleep', side_effect=deliver_remaining_queue) as sleep:
            Command(stdout=output).check_worker_queues()

        sleep.assert_called_once()
        self.assertIn('New Beat heartbeats received from all configured worker queues.', output.getvalue())
