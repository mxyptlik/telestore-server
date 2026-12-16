from unittest.mock import Mock, patch

from django.test import TestCase, override_settings

from core.alerts import deliver_operational_alert, record_operational_alert
from core.models import OperationalAlert


@override_settings(FEATURE_FLAGS={'operational_alerts': True})
class OperationalAlertTests(TestCase):
    @override_settings(TELEGRAM_ALERT_BOT_TOKEN='example-key', SUPERADMIN_TELEGRAM_CHAT_ID='42')
    @patch('core.alerts.requests.post')
    def test_failed_delivery_never_persists_or_logs_credentials(self, post):
        from requests.exceptions import ConnectionError
        post.side_effect = ConnectionError('https://example.test/botexample-key/sendMessage')
        alert = record_operational_alert('upload.bot.failed', detail={'error': str(post.side_effect), 'job': 42})
        with self.assertLogs('core.alerts', level='WARNING') as logs:
            self.assertFalse(deliver_operational_alert(alert))
        alert.refresh_from_db()
        self.assertEqual(alert.detail, {'job': 42})
        self.assertEqual(alert.delivery_error, 'ConnectionError')
        self.assertNotIn('example-key', str(logs.output))
        self.assertNotIn('example-key', post.call_args.kwargs['data']['text'])

    @override_settings(TELEGRAM_ALERT_BOT_TOKEN='example-key', SUPERADMIN_TELEGRAM_CHAT_ID='42')
    @patch('core.alerts.requests.post')
    def test_beat_delivers_only_new_occurrences(self, post):
        from core.tasks import deliver_pending_operational_alerts
        record_operational_alert('upload.bot.failed')
        self.assertEqual(deliver_pending_operational_alerts()['delivered'], 1)
        self.assertEqual(deliver_pending_operational_alerts()['delivered'], 0)
        record_operational_alert('upload.bot.failed')
        self.assertEqual(deliver_pending_operational_alerts()['delivered'], 1)
        self.assertEqual(post.call_count, 2)

    def test_duplicate_signal_is_deduplicated_and_counted(self):
        first = record_operational_alert('upload.bot.failed', dedupe_key='job:1', detail={'job': 1})
        second = record_operational_alert('upload.bot.failed', dedupe_key='job:1', detail={'job': 1})

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(OperationalAlert.objects.get(pk=first.pk).occurrence_count, 2)

    @override_settings(TELEGRAM_ALERT_BOT_TOKEN='123:alert', SUPERADMIN_TELEGRAM_CHAT_ID='42')
    @patch('core.alerts.requests.post')
    def test_delivery_marks_durable_alert_as_delivered(self, post):
        post.return_value = Mock()
        alert = record_operational_alert('upload.bot.failed', severity='critical')

        self.assertTrue(deliver_operational_alert(alert))
        alert.refresh_from_db()
        self.assertIsNotNone(alert.delivered_at)
        self.assertEqual(post.call_args.kwargs['data']['chat_id'], '42')

    @override_settings(TELEGRAM_ALERT_BOT_TOKEN='123:alert', SUPERADMIN_TELEGRAM_CHAT_ID='42')
    @patch('core.alerts.requests.post')
    def test_periodic_delivery_only_resends_on_a_new_occurrence(self, post):
        from core.tasks import deliver_pending_operational_alerts

        record_operational_alert('storage.offline')
        deliver_pending_operational_alerts()
        deliver_pending_operational_alerts()
        self.assertEqual(post.call_count, 1)
        record_operational_alert('storage.offline')
        deliver_pending_operational_alerts()
        self.assertEqual(post.call_count, 2)
