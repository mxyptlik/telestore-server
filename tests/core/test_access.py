"""Discovery and actual HTTP authorization must agree, including credential limits."""
from unittest.mock import patch
from django.contrib.auth.models import AnonymousUser
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import URLResolver, get_resolver, resolve

from core.access import ENDPOINTS, PERMISSIONS, PUBLIC_ROUTES, PermissionMiddleware, access_for, has_permission, role_for
from core.models import APIKey, User


class AccessPolicyTests(TestCase):
    def setUp(self):
        self.customer = User.objects.create_user(username='customer', email='customer@example.invalid', password='test')
        self.staff = User.objects.create_user(username='staff', is_staff=True)
        self.owner = User.objects.create_user(username='owner', is_staff=True, is_superuser=True)
        self.key = APIKey.objects.create(user=self.customer, name='SDK', key='test-access-key')

    def test_role_flags_and_inactive_precedence(self):
        self.assertEqual(role_for(AnonymousUser()), 'anonymous')
        for user, role in [(self.customer, 'customer'), (self.staff, 'staff'), (self.owner, 'superadmin')]:
            self.assertEqual(role_for(user), role)
        self.owner.is_active = False
        self.assertEqual(role_for(self.owner), 'inactive')
        self.assertFalse(has_permission(self.owner, 'platform.analytics'))
        self.assertFalse(has_permission(self.customer, 'invented.permission'))

    def test_current_user_session_and_alias_are_private_and_read_only(self):
        self.client.force_login(self.customer)
        for path in ('/auth/me/',):
            response = self.client.get(path)
            data = response.json()
            self.assertEqual(data['role'], 'customer')
            self.assertEqual(data['authentication'], 'session')
            self.assertEqual(data['user']['email'], self.customer.email)
            self.assertIn('files.list', data['permissions'])
            self.assertNotIn('platform.analytics', data['permissions'])
            self.assertNotIn('password', data['user'])
            self.assertEqual(response['Cache-Control'], 'private, no-store')
            self.assertEqual(self.client.post(path).status_code, 405)
        self.assertNotIn('access', self.client.get('/auth/settings/json/').json())
        self.assertNotIn('access', self.client.get('/auth/session/').json())
        self.assertEqual(set(data), {'user', 'role', 'authentication', 'permissions'})
        self.assertNotIn('backup_service', str(data))

    def test_unauthenticated_invalid_revoked_inactive_keys_cannot_discover(self):
        self.assertEqual(self.client.get('/auth/me/').status_code, 401)
        self.assertEqual(self.client.get('/auth/me/', HTTP_X_API_KEY='wrong').status_code, 401)
        self.customer.is_active = False
        self.customer.save(update_fields=['is_active'])
        self.assertEqual(self.client.get('/auth/me/', HTTP_X_API_KEY='test-access-key').status_code, 401)
        self.customer.is_active = True
        self.customer.save(update_fields=['is_active'])
        self.key.delete()
        self.assertEqual(self.client.get('/auth/me/', HTTP_X_API_KEY='test-access-key').status_code, 401)

    def test_api_key_discovery_does_not_inherit_cookie_only_privileges(self):
        APIKey.objects.create(user=self.owner, name='Owner key', key='owner-key')
        data = self.client.get('/auth/me/', HTTP_X_API_KEY='owner-key').json()
        self.assertEqual(data['role'], 'superadmin')
        self.assertEqual(data['authentication'], 'api_key')
        self.assertIn('files.upload', data['permissions'])
        self.assertNotIn('platform.analytics', data['permissions'])
        self.assertNotIn('keys.create', data['permissions'])
        self.assertNotIn('account.password', data['permissions'])
        self.assertNotIn('endpoints', data)
        self.assertNotIn('django_admin', data)
        self.assertEqual(self.client.get('/api/v1/ops/analytics/overview/', HTTP_X_API_KEY='owner-key').status_code, 401)

    def test_same_role_policy_controls_discovery_and_http_execution(self):
        self.client.force_login(self.customer)
        restricted = {**PERMISSIONS['files.list'], 'roles': ()}
        with patch.dict(PERMISSIONS, {'files.list': restricted}):
            self.assertNotIn('files.list', self.client.get('/auth/me/').json()['permissions'])
            self.assertEqual(self.client.get('/files/library/').status_code, 403)
            key_client = Client()
            response = key_client.get('/files/list/', HTTP_X_API_KEY='test-access-key')
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json()['permission'], 'files.list')

    def test_staff_has_backup_and_recovery_but_no_platform_console(self):
        self.client.force_login(self.staff)
        data = self.client.get('/auth/me/').json()
        self.assertIn('backups.run', data['permissions'])
        self.assertIn('files.restore_any', data['permissions'])
        self.assertNotIn('platform.analytics', data['permissions'])

    def test_no_role_catalogue_even_for_owner(self):
        self.client.force_login(self.owner)
        identity = self.client.get('/auth/me/').json()
        self.assertIn('platform.analytics', identity['permissions'])
        self.assertNotIn('roles', identity)
        self.assertNotIn('endpoints', identity)
        from core.access import ROUTE_RULES, ROLE_LABELS
        self.assertNotIn('ops_permissions', ROUTE_RULES)
        self.assertNotIn('current_permissions', ROUTE_RULES)
        self.assertNotIn('backup_service', ROLE_LABELS)

    def test_feature_availability_is_separate_from_grants_and_enforced(self):
        with override_settings(FEATURE_FLAGS={'api_uploads': False}):
            data = self.client.get('/auth/me/', HTTP_X_API_KEY='test-access-key').json()
            self.assertIn('files.upload', data['permissions'])
            response = self.client.post('/files/upload/', HTTP_X_API_KEY='test-access-key')
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json()['code'], 'feature_disabled')

    def test_internal_token_retains_only_backup_routes(self):
        with override_settings(INTERNAL_BACKUP_TOKEN='internal-test'):
            response = self.client.get('/files/backup/status/00000000-0000-0000-0000-000000000000/', HTTP_X_INTERNAL_TOKEN='internal-test')
            self.assertEqual(response.status_code, 404)  # Authorized, but the run does not exist.
            self.assertEqual(self.client.get('/auth/me/', HTTP_X_INTERNAL_TOKEN='internal-test').status_code, 401)
            self.assertEqual(self.client.get('/api/v1/ops/analytics/overview/', HTTP_X_INTERNAL_TOKEN='internal-test').status_code, 401)

    def test_registry_covers_all_business_json_routes_and_exact_methods(self):
        covered = {item.route for item in ENDPOINTS}
        seen = set()
        def walk(patterns):
            for pattern in patterns:
                if isinstance(pattern, URLResolver):
                    if pattern.namespace != 'admin':
                        walk(pattern.url_patterns)
                elif pattern.callback.__name__ != 'serve_react_app':
                    if pattern.name in covered:
                        seen.add(pattern.name)
                    elif pattern.name not in PUBLIC_ROUTES:
                        self.fail(f'New endpoint needs a permission policy: {pattern.name}')
        walk(get_resolver().url_patterns)
        self.assertEqual(covered, seen)
        self.assertEqual(len({(item.route, item.method) for item in ENDPOINTS}), len(ENDPOINTS))
        tool_names = [item.tool for item in ENDPOINTS if item.tool]
        self.assertEqual(len(tool_names), len(set(tool_names)))

    def test_undeclared_business_view_fails_closed(self):
        request = RequestFactory().get('/new-business-api/')
        request.user = self.customer
        request.resolver_match = type('Match', (), {'url_name': 'new_unmapped_api'})()
        def new_view(request):
            raise AssertionError('Unregistered view must never execute')
        new_view.__module__ = 'files.future_views'
        response = PermissionMiddleware(lambda req: None).process_view(request, new_view, (), {})
        self.assertEqual(response.status_code, 403)

    def test_registered_action_authentication_is_enforced_before_view(self):
        request = RequestFactory().get('/files/library/')
        request.user = AnonymousUser()
        request.resolver_match = type('Match', (), {'url_name': 'file_library'})()
        response = PermissionMiddleware(lambda req: None).process_view(request, lambda req: None, (), {})
        self.assertEqual(response.status_code, 401)

    def test_existing_object_isolation_is_preserved(self):
        from core.models import Folder
        folder = Folder.objects.create(owner=self.owner, name='Owner private')
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get('/files/library/', {'folder': folder.pk}).status_code, 404)
        self.assertEqual(self.client.post('/files/folders/', '{"name":"spoof","role":"superadmin"}', content_type='application/json').status_code, 400)
        self.assertEqual(self.client.get('/auth/me/').json()['role'], 'customer')
