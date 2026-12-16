from unittest.mock import patch

from django.contrib import admin
from django.contrib.sessions.models import Session
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from core.models import APIKey, User


class AccountRegressionTests(TestCase):
    def test_login_resolves_normalized_email_to_legacy_username(self):
        account = User.objects.create_user('legacy-account', email='Member@example.test',
                                           password='ValidSecure!2026')
        response = self.client.post('/auth/login/json/', {
            'email': ' member@EXAMPLE.test ', 'password': 'ValidSecure!2026',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(int(self.client.session['_auth_user_id']), account.pk)

    def test_expired_session_redirects_to_the_root_login_route(self):
        response = self.client.get('/auth/settings/json/')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/auth/login/?next=/auth/settings/json/')

    def test_database_rejects_duplicate_normalized_email(self):
        User.objects.create(username='first', email='Member@example.test')
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create(username='second', email='  member@example.test  ')
        User.objects.create(username='blank-one')
        User.objects.create(username='blank-two')

    def test_admin_creation_hashes_entered_password(self):
        self.client.force_login(User.objects.create_superuser('owner', 'owner@example.test', 'Admin1234!abcd'))
        result = self.client.post(reverse('admin:core_user_add'), {
            'username': 'created', 'usable_password': 'true',
            'password1': 'OtherSecure!2026', 'password2': 'OtherSecure!2026',
        })
        self.assertEqual(result.status_code, 302)
        account = User.objects.get(username='created')
        self.assertTrue(account.check_password('OtherSecure!2026'))
        self.assertNotEqual(account.password, 'OtherSecure!2026')

    def test_session_expiry_keeps_revoked_key_active_and_returns_json_error(self):
        user = User.objects.create_user('customer')
        key = APIKey.objects.create(user=user, key='test-key')
        response = self.client.delete(f'/api-key/delete/?id={key.pk}')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['code'], 'authentication_required')
        self.assertTrue(APIKey.objects.filter(pk=key.pk).exists())

    def test_settings_does_not_decode_other_customer_sessions(self):
        self.client.force_login(User.objects.create_user('member'))
        with patch.object(Session, 'get_decoded', side_effect=AssertionError('unexpected full session scan')):
            self.assertEqual(len(self.client.get('/auth/settings/json/').json()['sessions']), 1)

    def test_existing_email_cannot_be_registered_with_different_case(self):
        User.objects.create_user('Member@example.test', email='Member@example.test')
        response = self.client.post('/auth/signup/json/', {'name': 'Member', 'email': 'member@example.test',
            'password': 'ValidSecure!2026', 'confirm_password': 'ValidSecure!2026'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('email', response.json()['errors'])
