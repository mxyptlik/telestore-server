import re
from datetime import datetime, timedelta
from unittest.mock import patch

from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from core.models import User


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   PASSWORD_RESET_ORIGIN='https://files.example.test', PASSWORD_RESET_TIMEOUT=3600)
class PasswordRecoveryTests(TestCase):
    request_url = '/auth/password-reset/request/'
    confirm_url = '/auth/password-reset/confirm/'

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='member@example.test', email='member@example.test', password='OldPhrase!1987')

    def credentials(self):
        return {'uid': urlsafe_base64_encode(force_bytes(self.user.pk)),
                'token': default_token_generator.make_token(self.user),
                'password': 'NewLongPhrase!2049', 'password_confirm': 'NewLongPhrase!2049'}

    def test_request_is_neutral_and_email_uses_trusted_origin(self):
        known = self.client.post(self.request_url, {'email': self.user.email})
        unknown = self.client.post(self.request_url, {'email': 'absent@example.test'})
        self.assertEqual(known.status_code, 200)
        self.assertEqual(known.json(), unknown.json())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('https://files.example.test/auth/reset-password/', mail.outbox[0].body)
        self.assertNotIn('testserver', mail.outbox[0].body)
        self.assertIn('no-store', known['Cache-Control'])

    def test_reset_link_changes_password_once_and_does_not_sign_in(self):
        self.client.post(self.request_url, {'email': self.user.email})
        uid, token = re.search(r'/auth/reset-password/([^/]+)/([^/]+)/', mail.outbox[0].body).groups()
        data = dict(self.credentials(), uid=uid, token=token)
        self.assertEqual(self.client.post(self.confirm_url, data).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(data['password']))
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertEqual(self.client.post(self.confirm_url, data).status_code, 400)

    def test_password_policy_mismatch_and_tampered_token(self):
        data = self.credentials()
        self.assertEqual(self.client.post(self.confirm_url, dict(data, password_confirm='wrong')).status_code, 400)
        self.assertEqual(self.client.post(self.confirm_url, dict(data, password='short', password_confirm='short')).status_code, 400)
        self.assertEqual(self.client.post(self.confirm_url, dict(data, token='invalid')).status_code, 400)
        self.assertEqual(self.client.post(self.confirm_url, dict(data, uid='broken')).status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('OldPhrase!1987'))

    def test_expired_token_is_rejected(self):
        now = datetime.now()
        with patch.object(default_token_generator, '_now', return_value=now - timedelta(hours=2)):
            data = self.credentials()
        self.assertEqual(self.client.post(self.confirm_url, data).status_code, 400)

    def test_reset_uses_registration_complexity_requirements(self):
        data = dict(self.credentials(), password='lowercasewithoutdigits', password_confirm='lowercasewithoutdigits')
        self.assertEqual(self.client.post(self.confirm_url, data).status_code, 400)

    def test_normalized_mailbox_receives_one_recovery_link(self):
        self.assertEqual(self.client.post(self.request_url, {'email': self.user.email.upper()}).status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

    def test_inactive_and_google_only_accounts_are_not_mailed(self):
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])
        inactive = self.client.post(self.request_url, {'email': self.user.email})
        self.user.is_active = True
        self.user.set_unusable_password()
        self.user.save(update_fields=['is_active', 'password'])
        google = self.client.post(self.request_url, {'email': self.user.email})
        self.assertEqual(inactive.json(), google.json())
        self.assertEqual(len(mail.outbox), 0)

    def test_limits_and_csrf_are_enforced(self):
        for _ in range(5):
            self.assertEqual(self.client.post(self.request_url, {'email': self.user.email}).status_code, 200)
        self.assertEqual(len(mail.outbox), 3)
        for _ in range(15):
            self.client.post(self.request_url, {'email': 'absent@example.test'})
        self.assertEqual(self.client.post(self.request_url, {'email': self.user.email}).status_code, 429)
        self.assertEqual(Client(enforce_csrf_checks=True).post(self.confirm_url, self.credentials()).status_code, 403)

    def test_missing_or_untrusted_origin_fails_before_sending(self):
        for origin in ('', 'http://outside.example', 'https://files.example/path', 'https://a:b@files.example'):
            with override_settings(PASSWORD_RESET_ORIGIN=origin):
                self.assertEqual(self.client.post(self.request_url, {'email': self.user.email}).status_code, 503)
        self.assertEqual(len(mail.outbox), 0)

    def test_delivery_failure_does_not_disclose_account_and_json_is_supported(self):
        with patch('authentication.password_reset.send_mail', side_effect=RuntimeError('private smtp text')):
            result = self.client.post(self.request_url, {'email': self.user.email}, content_type='application/json')
        self.assertEqual(result.status_code, 200)
        self.assertNotIn('private', result.content.decode())
        self.assertEqual(self.client.get(self.request_url).status_code, 405)

    def test_password_reset_invalidates_existing_sessions(self):
        other_browser = Client()
        other_browser.force_login(self.user)
        self.assertEqual(self.client.post(self.confirm_url, self.credentials()).status_code, 200)
        self.assertFalse(other_browser.get('/auth/session/').json()['authenticated'])

@override_settings(PASSWORD_RESET_TRUSTED_PROXIES=('127.0.0.1',))
class PasswordResetProxyTests(TestCase):
    def test_forwarded_address_requires_trusted_proxy(self):
        from django.test import RequestFactory
        from authentication.password_reset import _client_address

        request = RequestFactory().post('/', REMOTE_ADDR='192.0.2.1', HTTP_X_REAL_IP='192.0.2.9')
        self.assertEqual(_client_address(request), '192.0.2.1')
        request.META['REMOTE_ADDR'] = '127.0.0.1'
        self.assertEqual(_client_address(request), '192.0.2.9')
        request.META['HTTP_X_REAL_IP'] = '192.0.2.9, 192.0.2.1'
        self.assertEqual(_client_address(request), '127.0.0.1')
