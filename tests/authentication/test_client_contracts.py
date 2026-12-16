import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase, override_settings

from core.models import User


class ClientSessionContractTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='owner@example.com', email='owner@example.com',
            full_name='Account Owner', password='StrongPass123!')
        self.client.force_login(self.user)

    def test_superuser_is_not_implied_by_staff_status(self):
        for staff, superuser in [(False, False), (True, False), (True, True)]:
            User.objects.filter(pk=self.user.pk).update(is_staff=staff, is_superuser=superuser)
            response = self.client.get('/auth/session/')
            self.assertEqual(response.json()['user'], {'email': self.user.email,
                'full_name': 'Account Owner', 'is_superuser': superuser})
            self.assertEqual(response['Cache-Control'], 'private, no-store')

    def test_preferences_roundtrip_and_partial_updates(self):
        defaults = {'theme': 'light', 'email_notifications': True, 'reduced_motion': False}
        self.assertEqual(self.client.get('/auth/session/').json()['preferences'], defaults)
        for theme in ('dark', 'system', 'light'):
            response = self.client.post('/auth/settings/preferences/', {
                'theme': theme, 'email_notifications': 'false', 'reduced_motion': 'true'})
            expected = {'theme': theme, 'email_notifications': False, 'reduced_motion': True}
            self.assertEqual(response.json()['preferences'], expected)
            self.assertEqual(self.client.get('/auth/settings/json/').json()['preferences'], expected)
            self.assertEqual(self.client.get('/auth/session/').json()['preferences'], expected)
        response = self.client.post('/auth/settings/preferences/', {'reduced_motion': 'false'})
        self.assertEqual(response.json()['preferences'], {'theme': 'light', 'email_notifications': False, 'reduced_motion': False})
        self.assertEqual(self.client.post('/auth/settings/preferences/', {'theme': 'wrong'}).status_code, 400)
        self.assertEqual(self.client.post('/auth/settings/preferences/', {'email_notifications': 'maybe'}).status_code, 400)
        self.assertFalse(self.client.get('/auth/session/').json()['preferences']['email_notifications'])

    def test_logout_session_does_not_expose_previous_user(self):
        self.client.logout()
        self.assertEqual(self.client.get('/auth/session/').json(), {'authenticated': False, 'user': None})


class AuthenticationPageCompatibilityTests(TestCase):
    def test_auth_get_uses_built_spa_and_sets_csrf_cookie(self):
        with tempfile.TemporaryDirectory() as directory:
            dist = Path(directory) / 'frontend' / 'dist'
            dist.mkdir(parents=True)
            (dist / 'index.html').write_text('<html>Modern client</html>', encoding='utf-8')
            with override_settings(BASE_DIR=Path(directory)):
                for path in ('/auth/login/', '/auth/signup/'):
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertContains(response, 'Modern client')
                    self.assertIn('csrftoken', response.cookies)

    def test_missing_build_reports_setup_instead_of_another_frontend(self):
        with tempfile.TemporaryDirectory() as directory, override_settings(BASE_DIR=Path(directory)):
            for path in ('/auth/login/', '/auth/signup/'):
                response = self.client.get(path)
                self.assertContains(response, 'React frontend build not found', status_code=501)

    def test_legacy_post_login_remains_compatible_even_with_build(self):
        User.objects.create_user(username='old@example.com', password='LegacyPass123!')
        response = self.client.post('/auth/login/', {'email': 'old@example.com', 'password': 'LegacyPass123!'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.client.get('/auth/session/').json()['authenticated'])

    @patch('authentication.views.assign_user_to_dining_room')
    def test_legacy_post_signup_remains_compatible(self, assign):
        response = self.client.post('/auth/signup/', {'name': 'New User', 'email': 'new@example.com',
            'password': 'NewPass123456!', 'confirm_password': 'NewPass123456!'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(User.objects.get(email='new@example.com').full_name, 'New User')
        assign.assert_called_once()
