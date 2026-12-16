from unittest.mock import patch

from django.db import OperationalError
from django.test import TestCase, override_settings

from core.models import User
from operations.models import RequestMinute


class DeploymentProbeTests(TestCase):
    def test_fresh_empty_database_is_ready(self):
        self.assertFalse(User.objects.exists())

        response = self.client.get('/readyz/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ready'})
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertFalse(RequestMinute.objects.exists())

    @patch('core.health.User.objects.exists', side_effect=OperationalError('private database endpoint'))
    def test_database_failure_changes_readiness_without_affecting_liveness(self, exists):
        with self.assertNumQueries(0):
            live = self.client.get('/healthz/')
        self.assertEqual(live.json(), {'status': 'alive'})
        self.assertIn('no-store', live.headers['Cache-Control'])
        exists.assert_not_called()

        ready = self.client.get('/readyz/')
        self.assertEqual(ready.status_code, 503)
        self.assertEqual(ready.json(), {'status': 'unavailable'})
        self.assertIn('no-store', ready.headers['Cache-Control'])
        self.assertFalse(RequestMinute.objects.exists())

    def test_both_probes_accept_head_and_reject_writes(self):
        for path in ('/healthz/', '/readyz/'):
            with self.subTest(path=path):
                response = self.client.head(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, b'')
                self.assertEqual(self.client.post(path).status_code, 405)

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_private_http_probes_work_without_redirecting_other_app_paths(self):
        self.assertEqual(self.client.get('/healthz/').status_code, 200)
        self.assertEqual(self.client.get('/readyz/').status_code, 200)
        self.assertEqual(self.client.get('/readyz/extra').status_code, 301)
        self.assertEqual(self.client.get('/').status_code, 301)
