"""Versioned role/action/HTTP catalogue shared by discovery and enforcement.

This is a coarse action gate. Existing object ownership, credential binding,
CSRF, feature, retention and command-state checks remain mandatory.
"""
from dataclasses import dataclass
import secrets

from django.conf import settings
from django.http import JsonResponse
from django.utils.deprecation import MiddlewareMixin

VERSION = '1'
ROLE_LABELS = {'anonymous': 'Visitor', 'customer': 'Customer', 'staff': 'Staff',
               'superadmin': 'Owner / superadmin', 'inactive': 'Inactive account'}


def role_for(user):
    if not user or not user.is_authenticated:
        return 'anonymous'
    if not user.is_active:
        return 'inactive'
    return 'superadmin' if user.is_superuser else 'staff' if user.is_staff else 'customer'


# Stable permission identifiers are not translated labels or Django model perms.
PERMISSIONS = {}
ENDPOINTS = []


@dataclass(frozen=True)
class Endpoint:
    route: str
    method: str
    path: str
    permission: str
    auth: tuple
    scope: str
    sdk: str = ''
    tool: str = ''


def permission(code, label, roles=('customer', 'staff', 'superadmin'), *, destructive=False):
    PERMISSIONS[code] = {'label': label, 'roles': roles, 'destructive': destructive}


def endpoint(route, methods, path, code, auth=('session',), scope='own', sdk='', tool=''):
    for method in methods.split():
        ENDPOINTS.append(Endpoint(route, method, path, code, auth, scope, sdk, tool))


for code, label in [
    ('account.read', 'Read your account and permissions'),
    ('account.update', 'Update your profile'), ('account.password', 'Change your password'),
    ('account.preferences', 'Update your preferences'), ('account.sessions', 'Manage your sessions'),
    ('keys.read', 'List your API keys'), ('keys.create', 'Create an API key'), ('keys.revoke', 'Revoke your API keys'),
    ('usage.read', 'Read your storage usage'), ('docs.read', 'Read SDK documentation metadata'),
    ('files.list', 'List and search your files'), ('files.upload', 'Upload files'),
    ('uploads.read', 'Check your upload status'), ('uploads.retry', 'Retry an eligible upload'),
    ('files.view', 'Preview files you can access'), ('files.download', 'Download files you can access'),
    ('files.update', 'Rename, move and star your files'), ('files.share', 'Manage your share links'),
    ('trash.read', 'List your Trash'), ('files.restore', 'Restore your retained files'),
    ('replicas.read', 'Inspect your file replicas'), ('folders.read', 'List your folders'),
    ('folders.create', 'Create folders'), ('folders.update', 'Rename folders'),
]:
    permission(code, label)
for code, label in [('files.delete', 'Move your files to Trash'), ('files.purge', 'Permanently delete an eligible file'),
                    ('replicas.delete', 'Remove an eligible replica'), ('folders.delete', 'Delete an empty folder')]:
    permission(code, label, destructive=True)
permission('files.restore_any', 'Perform staff recovery of retained files', ('staff', 'superadmin'))
permission('backups.run', 'Start a replica backup', ('staff', 'superadmin'))
permission('backups.read', 'Read backup run status', ('staff', 'superadmin'))
for code, label in [('platform.analytics', 'Read platform analytics'), ('platform.users', 'Read platform accounts'),
                    ('platform.uploads', 'Read platform upload jobs'), ('platform.downloads', 'Read platform delivery metrics'),
                    ('platform.services', 'Read service evidence'), ('platform.incidents', 'Read operational incidents'),
                    ('platform.audit', 'Read operational audit records'), ('platform.retry', 'Preview and execute eligible owner retries')]:
    permission(code, label, ('superadmin',))

permission('platform.backups.read', 'Read backup history', ('superadmin',))
permission('platform.backups.run', 'Start backup', ('superadmin',))
endpoint('ops_backups', 'GET', '/api/v1/ops/backups/', 'platform.backups.read', scope='platform')
endpoint('ops_backups', 'POST', '/api/v1/ops/backups/', 'platform.backups.run', scope='platform')

KEY_OR_SESSION = ('session', 'api_key')
for route, path in [('current_user', '/auth/me/')]:
    endpoint(route, 'GET', path, 'account.read', KEY_OR_SESSION, 'self',
             'me' if route == 'current_user' else 'permissions',
             'account_get' if route == 'current_user' else 'account_permissions')
endpoint('session_status', 'GET', '/auth/session/', 'account.read', scope='self')
endpoint('settings_json', 'GET', '/auth/settings/json/', 'account.read', scope='self')
for route, path, code in [
    ('settings_profile_update', 'profile', 'account.update'), ('settings_password_update', 'password', 'account.password'),
    ('settings_preferences_update', 'preferences', 'account.preferences'), ('settings_revoke_session', 'sessions/revoke', 'account.sessions')]:
    endpoint(route, 'POST', f'/auth/settings/{path}/', code, scope='self')
endpoint('api_keys_json', 'GET', '/api-keys/json/', 'keys.read', scope='self')
endpoint('generate_api_key', 'POST', '/api-key/generate/', 'keys.create', scope='self')
endpoint('delete_api_key', 'POST DELETE', '/api-key/delete/', 'keys.revoke', scope='self')
for route, path in [('dashboard_home_json', '/dashboard/json/'), ('analytics_page_json', '/dashboard/analytics/json/'),
                    ('storage_usage_json', '/dashboard/usage/json/')]:
    endpoint(route, 'GET', path, 'usage.read')
endpoint('client_library_docs_json', 'GET', '/docs/client-library/json/', 'docs.read', scope='public_documentation')
endpoint('file_library', 'GET', '/files/library/', 'files.list')
endpoint('list_files', 'GET', '/files/list/', 'files.list', ('api_key',), sdk='list_files', tool='files_list')
endpoint('uploaded_files_page_json', 'GET', '/files/uploaded/json/', 'files.list')
endpoint('upload_file', 'POST', '/files/upload/', 'files.upload', ('api_key',), sdk='upload', tool='files_upload')
endpoint('upload_file_session', 'POST', '/files/upload/session/', 'files.upload')
endpoint('create_resumable_upload', 'POST GET', '/files/upload/resumable/', 'files.upload')
endpoint('resumable_upload_chunk', 'HEAD PATCH GET DELETE', '/files/upload/resumable/{upload_id}/', 'files.upload')
endpoint('complete_resumable_upload', 'POST', '/files/upload/resumable/{upload_id}/complete/', 'files.upload')
endpoint('upload_dedup_check', 'POST', '/files/upload/dedup-check/', 'files.upload')
endpoint('api_upload_dedup_check', 'POST', '/files/upload/api/dedup-check/', 'files.upload', ('api_key',), 'creating_key')
endpoint('api_create_resumable_upload', 'POST', '/files/upload/api/resumable/', 'files.upload', ('api_key',), 'creating_key', 'upload_resumable_async')
endpoint('api_create_resumable_upload', 'GET', '/files/upload/api/resumable/', 'files.upload', ('api_key',), 'creating_key')
endpoint('api_resumable_upload_chunk', 'HEAD PATCH GET DELETE', '/files/upload/api/resumable/{upload_id}/', 'files.upload', ('api_key',), 'creating_key')
endpoint('api_complete_resumable_upload', 'POST', '/files/upload/api/resumable/{upload_id}/complete/', 'files.upload', ('api_key',), 'creating_key', 'upload_resumable')
endpoint('upload_status', 'GET', '/files/upload/status/{task_id}/', 'uploads.read', KEY_OR_SESSION, 'creating_key_or_owner_session', 'get_upload_status', 'uploads_status')
endpoint('upload_job_status', 'GET', '/files/upload/jobs/{upload_id}/', 'uploads.read', KEY_OR_SESSION, 'creating_key_or_owner_session')
endpoint('upload_request_status', 'GET', '/files/upload/requests/{request_id}/', 'uploads.read', ('api_key',), 'creating_key')
endpoint('retry_upload', 'POST', '/files/upload/retry/{upload_id}/', 'uploads.retry', KEY_OR_SESSION, 'creating_key_or_owner_session', 'retry_upload', 'uploads_retry')
for route, mode in [('view_file', 'view'), ('download_file', 'download')]:
    endpoint(route, 'GET', f'/files/{mode}/{{file_id}}/', f'files.{mode}', ('session', 'api_key', 'public_share'), 'own_or_valid_public_share', 'download' if mode == 'download' else '', f'files_{mode}')
endpoint('file_metadata', 'PATCH', '/files/metadata/{file_id}/', 'files.update')
endpoint('update_file_sharing', 'POST', '/files/share/{file_id}/', 'files.share', KEY_OR_SESSION, sdk='share', tool='files_share')
endpoint('delete_file_api', 'DELETE', '/files/delete/{file_id}/', 'files.delete', KEY_OR_SESSION, sdk='delete', tool='files_delete')
endpoint('delete_file_session', 'DELETE', '/files/delete/{file_id}/session/', 'files.delete')
endpoint('file_trash', 'GET', '/files/trash/', 'trash.read', KEY_OR_SESSION, sdk='list_trash', tool='trash_list')
endpoint('restore_file', 'POST', '/files/restore/{file_id}/', 'files.restore', KEY_OR_SESSION, 'own_or_staff_recovery', 'restore', 'files_restore')
endpoint('permanently_delete_file', 'DELETE', '/files/purge/{file_id}/', 'files.purge', KEY_OR_SESSION, 'own_after_retention_and_policy', 'permanently_delete', 'files_purge')
endpoint('file_replicas', 'GET', '/files/replicas/{file_id}/', 'replicas.read', KEY_OR_SESSION, sdk='list_replicas', tool='replicas_list')
endpoint('delete_replica', 'DELETE', '/files/replicas/{file_id}/{replica_id}/', 'replicas.delete', KEY_OR_SESSION, 'own_with_verified_survivor', 'delete_replica', 'replicas_delete')
endpoint('file_folders', 'GET', '/files/folders/', 'folders.read')
endpoint('file_folders', 'POST', '/files/folders/', 'folders.create')
endpoint('file_folder_detail', 'PATCH', '/files/folders/{folder_id}/', 'folders.update')
endpoint('file_folder_detail', 'DELETE', '/files/folders/{folder_id}/', 'folders.delete', scope='own_empty_folder')
endpoint('backup_dining_rooms', 'POST', '/files/backup/', 'backups.run', ('session', 'internal_token'), 'platform')
endpoint('backup_status', 'GET', '/files/backup/status/{run_id}/', 'backups.read', ('session', 'internal_token'), 'platform')
for route, path, code in [
    ('ops_overview', 'analytics/overview', 'platform.analytics'), ('ops_timeseries', 'analytics/timeseries', 'platform.analytics'),
    ('ops_users', 'users', 'platform.users'), ('ops_uploads', 'uploads/summary', 'platform.uploads'),
    ('ops_failed_uploads', 'uploads/failed', 'platform.uploads'),
    ('ops_parked_parts', 'uploads/parked-parts', 'platform.uploads'), ('ops_downloads', 'downloads/summary', 'platform.downloads'),
    ('ops_services', 'services', 'platform.services'), ('ops_incidents', 'incidents', 'platform.incidents'),
    ('ops_audit', 'audit', 'platform.audit'), ('ops_command_status', 'commands/{receipt_id}', 'platform.retry')]:
    endpoint(route, 'GET', f'/api/v1/ops/{path}/', code, scope='platform')
for route, action in [('ops_retry_preview', 'preview'), ('ops_retry_execute', 'execute')]:
    endpoint(route, 'POST', f'/api/v1/ops/commands/retry/{action}/', 'platform.retry', scope='platform_confirmed_failure')
for route, action in [('ops_part_retry_preview', 'preview'), ('ops_part_retry_execute', 'execute')]:
    endpoint(route, 'POST', f'/api/v1/ops/commands/retry-part/{action}/', 'platform.retry', scope='platform_parked_part')

ROUTE_RULES = {}
for item in ENDPOINTS:
    ROUTE_RULES.setdefault(item.route, {})[item.method] = item


def has_permission(user, code):
    return role_for(user) in PERMISSIONS.get(code, {}).get('roles', ())


def api_key(request):
    if not hasattr(request, '_access_api_key'):
        from core.models import APIKey
        request._access_api_key = APIKey.authenticate(request.headers.get('x-api-key'))
    return request._access_api_key


def principal(request, allowed=KEY_OR_SESSION):
    if 'api_key' in allowed and request.headers.get('x-api-key'):
        key = api_key(request)
        return (key.user if key else None), 'api_key'
    if 'internal_token' in allowed:
        expected = settings.INTERNAL_BACKUP_TOKEN
        if expected and secrets.compare_digest(expected, request.headers.get('x-internal-token', '')):
            return None, 'internal_token'
    if 'session' in allowed and request.user.is_authenticated:
        return request.user, 'session'
    return None, 'public_share' if 'public_share' in allowed else 'anonymous'


def access_for(user, authentication='session'):
    role = role_for(user)
    codes = {item.permission for item in ENDPOINTS
             if role in PERMISSIONS[item.permission]['roles'] and authentication in item.auth}
    if has_permission(user, 'files.restore_any') and authentication in KEY_OR_SESSION:
        codes.add('files.restore_any')
    return {'role': role, 'authentication': authentication, 'permissions': sorted(codes)}


def current_user(request):
    if request.method != 'GET':
        return JsonResponse({'error': 'Use GET.'}, status=405)
    user, authentication = principal(request)
    if role_for(user) in {'anonymous', 'inactive'}:
        return JsonResponse({'error': 'Authentication required.'}, status=401)
    response = JsonResponse({'user': {'id': user.pk, 'username': user.username, 'email': user.email,
                                     'full_name': user.full_name, 'is_staff': user.is_staff,
                                     'is_superuser': user.is_superuser, 'is_active': user.is_active},
                             **access_for(user, authentication)})
    response['Cache-Control'] = 'private, no-store'
    response['Vary'] = 'Cookie, x-api-key'
    return response


PUBLIC_ROUTES = {'signup', 'login', 'logout', 'signup_json', 'login_json', 'google_auth_json',
                 'logout_json', 'csrf_cookie', 'session_status', 'password_reset_request', 'password_reset_confirm',
                 'liveness', 'readiness'}

# Preserve existing session-login redirects without delegating unauthenticated
# requests to a business view. These routes already used @login_required.
LOGIN_REDIRECT_ROUTES = {
    'settings_json', 'settings_profile_update', 'settings_password_update',
    'settings_preferences_update', 'settings_revoke_session', 'api_keys_json',
    'generate_api_key', 'dashboard_home_json', 'analytics_page_json',
    'storage_usage_json', 'client_library_docs_json', 'uploaded_files_page_json',
    'upload_file_session', 'create_resumable_upload', 'resumable_upload_chunk',
    'complete_resumable_upload', 'delete_file_session', 'upload_dedup_check',
}
LEGACY_FORBIDDEN_ROUTES = {'upload_status', 'upload_job_status', 'retry_upload',
                         'update_file_sharing', 'backup_dining_rooms', 'backup_status'}


class PermissionMiddleware(MiddlewareMixin):
    def process_view(self, request, callback, args, kwargs):
        from core.views import serve_react_app
        match = request.resolver_match
        route = match.url_name if match else None
        if callback is serve_react_app or route in PUBLIC_ROUTES:
            return None
        rules = ROUTE_RULES.get(route)
        if rules is None:
            if getattr(callback, '__module__', '').split('.')[0] in {'files', 'core', 'operations', 'authentication'}:
                return JsonResponse({'error': 'Endpoint has no permission policy.', 'code': 'permission_policy_missing'}, status=403)
            return None  # Django admin uses its own model-permission enforcement.
        item = rules.get(request.method)
        if item is None:
            response = JsonResponse({'error': 'Method not allowed.'}, status=405)
            response['Allow'] = ', '.join(sorted(rules))
            return response
        user, auth = principal(request, item.auth)
        if auth == 'public_share' and user is None:
            return None  # The file view validates the actual public/signed share.
        if auth == 'internal_token':
            return None  # A service credential, never a user role; backup view validates it.
        role = role_for(user)
        if role == 'anonymous':
            if route in LOGIN_REDIRECT_ROUTES:
                from django.contrib.auth.views import redirect_to_login
                return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
            return JsonResponse({'error': 'Authentication required.', 'code': 'authentication_required'},
                                status=403 if route in LEGACY_FORBIDDEN_ROUTES else 401)
        if role not in PERMISSIONS[item.permission]['roles']:
            return JsonResponse({'error': 'Permission denied.', 'code': 'permission_denied',
                                 'permission': item.permission}, status=403)
        return None
