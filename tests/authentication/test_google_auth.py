from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from authentication import views as auth_views


User = get_user_model()


@override_settings(
    GOOGLE_CLIENT_ID='google-client-id',
    GOOGLE_CLIENT_IDS=['google-client-id'],
    GOOGLE_AUTH_CLOCK_SKEW_SECONDS=10,
)
class GoogleAuthJsonViewTests(TestCase):
    def test_rejects_missing_credential(self):
        response = self.client.post(reverse('google_auth_json'), data={})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['errors']['credential'], 'Google credential is required.')

    @patch('authentication.views._verify_google_credential')
    def test_rejects_automatic_email_linking(self, verify_mock):
        existing_user = User.objects.create_user(
            username='existing@example.com',
            email='existing@example.com',
            password='StrongPass123!@#',
            full_name='Existing User',
        )
        verify_mock.return_value = {
            'email': 'existing@example.com',
            'name': 'Existing User',
            'email_verified': True,
            'sub': 'test-google-subject',
            'aud': 'google-client-id',
            'iss': 'https://accounts.google.com',
        }

        response = self.client.post(
            reverse('google_auth_json'),
            data={'credential': 'mock-google-token'},
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['status'], 'error')

        session_response = self.client.get(reverse('session_status'))
        self.assertEqual(session_response.status_code, 200)
        self.assertFalse(session_response.json()['authenticated'])
        existing_user.refresh_from_db()
        self.assertIsNone(existing_user.google_subject)
        self.assertEqual(User.objects.filter(email='existing@example.com').count(), 1)

    @patch('authentication.views.assign_user_to_dining_room')
    @patch('authentication.views._verify_google_credential')
    def test_creates_new_user_and_assigns_dining_room(self, verify_mock, assign_mock):
        verify_mock.return_value = {
            'email': 'newuser@example.com',
            'name': 'New User',
            'email_verified': True,
            'sub': 'test-google-subject',
            'aud': 'google-client-id',
            'iss': 'https://accounts.google.com',
        }

        response = self.client.post(
            reverse('google_auth_json'),
            data={'credential': 'mock-google-token'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'success')

        created_user = User.objects.get(email='newuser@example.com')
        self.assertEqual(created_user.username, 'newuser@example.com')
        self.assertEqual(created_user.full_name, 'New User')
        self.assertFalse(created_user.has_usable_password())
        self.assertEqual(created_user.google_subject, 'test-google-subject')
        assign_mock.assert_called_once_with(created_user)

    @patch('authentication.views.assign_user_to_dining_room', side_effect=Exception('telegram failed'))
    @patch('authentication.views._verify_google_credential')
    def test_rolls_back_user_creation_when_dining_room_assignment_fails(self, verify_mock, _assign_mock):
        verify_mock.return_value = {
            'email': 'rollback@example.com',
            'name': 'Rollback User',
            'email_verified': True,
            'sub': 'test-google-subject',
            'aud': 'google-client-id',
            'iss': 'https://accounts.google.com',
        }

        response = self.client.post(
            reverse('google_auth_json'),
            data={'credential': 'mock-google-token'},
        )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json()['errors']['global'],
            'Unable to finish account provisioning right now. Please try again.',
        )
        self.assertFalse(User.objects.filter(email='rollback@example.com').exists())

    @patch('authentication.views._verify_google_credential', side_effect=ValueError('Google email address is not verified.'))
    def test_returns_clear_token_validation_errors(self, _verify_mock):
        response = self.client.post(
            reverse('google_auth_json'),
            data={'credential': 'mock-google-token'},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()['errors']['credential'],
            'Google email address is not verified.',
        )

    @patch('authentication.views._verify_google_credential', side_effect=Exception('bad signature'))
    def test_returns_clear_error_for_invalid_google_token(self, _verify_mock):
        response = self.client.post(
            reverse('google_auth_json'),
            data={'credential': 'mock-google-token'},
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.json()['errors']['credential'],
            'Unable to verify Google sign-in token.',
        )


class GoogleTokenVerificationHelperTests(TestCase):
    @override_settings(
        GOOGLE_CLIENT_ID='google-client-id',
        GOOGLE_CLIENT_IDS=['google-client-id'],
        GOOGLE_AUTH_CLOCK_SKEW_SECONDS=10,
    )
    @patch('authentication.views.id_token.verify_oauth2_token')
    def test_passes_clock_skew_to_google_library(self, verify_token_mock):
        verify_token_mock.return_value = {
            'aud': 'google-client-id',
            'iss': 'https://accounts.google.com',
            'email': 'clock@example.com',
            'email_verified': True,
            'sub': 'test-google-subject',
        }

        auth_views._verify_google_credential('sample-credential')

        args, kwargs = verify_token_mock.call_args
        self.assertEqual(args[0], 'sample-credential')
        self.assertEqual(kwargs['clock_skew_in_seconds'], 10)

    @override_settings(
        GOOGLE_CLIENT_ID='google-client-id',
        GOOGLE_CLIENT_IDS=['google-client-id'],
        GOOGLE_AUTH_CLOCK_SKEW_SECONDS=22,
    )
    @patch('authentication.views.id_token.verify_oauth2_token')
    def test_respects_custom_clock_skew_value(self, verify_token_mock):
        verify_token_mock.return_value = {
            'aud': 'google-client-id',
            'iss': 'https://accounts.google.com',
            'email': 'custom-skew@example.com',
            'email_verified': True,
            'sub': 'test-google-subject',
        }

        auth_views._verify_google_credential('sample-credential')

        _, kwargs = verify_token_mock.call_args
        self.assertEqual(kwargs['clock_skew_in_seconds'], 22)

    @override_settings(
        GOOGLE_CLIENT_ID='',
        GOOGLE_CLIENT_IDS=[],
        GOOGLE_AUTH_CLOCK_SKEW_SECONDS=10,
    )
    def test_requires_google_client_id_configuration(self):
        with self.assertRaisesMessage(ValueError, 'Google auth is not configured.'):
            auth_views._verify_google_credential('sample-credential')

    @override_settings(
        GOOGLE_CLIENT_ID='google-client-id',
        GOOGLE_CLIENT_IDS=['google-client-id'],
        GOOGLE_AUTH_CLOCK_SKEW_SECONDS=10,
    )
    @patch('authentication.views.id_token.verify_oauth2_token')
    def test_rejects_wrong_audience(self, verify_token_mock):
        verify_token_mock.return_value = {
            'aud': 'wrong-client-id',
            'iss': 'https://accounts.google.com',
            'email': 'wrong-aud@example.com',
            'email_verified': True,
            'sub': 'test-google-subject',
        }

        with self.assertRaisesMessage(ValueError, 'Google token audience is invalid.'):
            auth_views._verify_google_credential('sample-credential')

    @override_settings(
        GOOGLE_CLIENT_ID='google-client-id',
        GOOGLE_CLIENT_IDS=['google-client-id'],
        GOOGLE_AUTH_CLOCK_SKEW_SECONDS=10,
    )
    @patch('authentication.views.id_token.verify_oauth2_token')
    def test_rejects_unverified_email(self, verify_token_mock):
        verify_token_mock.return_value = {
            'aud': 'google-client-id',
            'iss': 'https://accounts.google.com',
            'email': 'unverified@example.com',
            'email_verified': False,
        }

        with self.assertRaisesMessage(ValueError, 'Google email address is not verified.'):
            auth_views._verify_google_credential('sample-credential')
