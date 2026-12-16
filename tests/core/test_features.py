from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import TestCase, RequestFactory, override_settings

from core.features import FeatureMiddleware, enabled
from files.views import can_access_file, retry_upload_job


class FeatureTests(TestCase):
    def test_disabled_flags_cover_browser_receipts_and_library(self):
        receipt = 'ca07eda0-b534-42e8-a1ad-e719a83c60fb'
        for method, path, flag in [
            ('post', '/files/upload/resumable/', 'dashboard_uploads'),
            ('patch', f'/files/upload/resumable/{receipt}/', 'dashboard_uploads'),
            ('post', f'/files/upload/resumable/{receipt}/complete/', 'dashboard_uploads'),
            ('get', '/files/library/', 'file_listing'),
        ]:
            with self.subTest(path=path), override_settings(FEATURE_FLAGS={flag: False}):
                response = getattr(self.client, method)(path)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()['feature'], flag)

    # Full HTTP requests now persist real request telemetry, even when a feature
    # rejects the request before its view runs. Use an isolated test database.
    def test_disabled_upload_prevents_view_execution(self):
        with override_settings(FEATURE_FLAGS={'api_uploads': False}), \
                patch('files.views.upload_file_with_bot_pool') as bot_upload, \
                patch('files.views.upload_file_via_user_client') as session_upload:
            response = self.client.post('/files/upload/')
        bot_upload.assert_not_called()
        session_upload.assert_not_called()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['code'], 'feature_disabled')
        self.assertEqual(response.json()['feature'], 'api_uploads')

    def test_disabled_sharing_preserves_owner_access(self):
        request = RequestFactory().get('/')
        request.user = SimpleNamespace(is_authenticated=True, id=7)
        file = SimpleNamespace(uploader_id=7)
        with override_settings(FEATURE_FLAGS={'public_sharing': False}):
            self.assertTrue(can_access_file(request, file, 'view'))
            request.user = SimpleNamespace(is_authenticated=False)
            self.assertFalse(can_access_file(request, file, 'view'))

    def test_retry_command_cannot_bypass_flag(self):
        with override_settings(FEATURE_FLAGS={'upload_retry': False}):
            with self.assertRaisesMessage(ValueError, 'disabled'):
                retry_upload_job(None)

    def test_unknown_or_nonboolean_policy_is_rejected(self):
        with self.assertRaises(KeyError):
            enabled('typo')
        with override_settings(FEATURE_FLAGS={'signup': 'false'}):
            with self.assertRaises(ValueError):
                enabled('signup')

    def test_disabling_login_does_not_block_logout(self):
        middleware = FeatureMiddleware(Mock())
        request = RequestFactory().post('/')
        request.resolver_match = SimpleNamespace(url_name='logout_json')
        with override_settings(FEATURE_FLAGS={'password_login': False}):
            self.assertIsNone(middleware.process_view(request, Mock(), (), {}))
