"""Deployment feature policy. Authorization remains mandatory for every feature."""
from dataclasses import dataclass

from django.conf import settings
from django.http import JsonResponse
from django.utils.deprecation import MiddlewareMixin


@dataclass(frozen=True)
class Feature:
    description: str
    default: bool = True


FEATURES = {
    'signup': Feature('Password registration through either signup route.'),
    'password_login': Feature('Password login; logout and session revocation remain available.'),
    'google_login': Feature('Google identity authentication.'),
    'api_key_creation': Feature('Generate new API keys; existing keys and revocation remain available.'),
    'api_uploads': Feature('Accept new API-key uploads.'),
    'dashboard_uploads': Feature('Accept new session uploads.'),
    'upload_retry': Feature('Retry failed staged jobs via API or management command.'),
    'file_listing': Feature('File list endpoints.'),
    'file_view': Feature('Inline file delivery.'),
    'file_download': Feature('Attachment file delivery, including SDK downloads.'),
    'file_deletion': Feature('Move owned files to the recycle bin.'),
    'file_restore': Feature('Restore retained files; owner recovery window remains enforced.'),
    'replica_deletion': Feature('Remove extra copies while preserving a verified survivor.'),
    'database_backups': Feature('Create encrypted native database backups. Decryption for recovery remains available.'),
    'public_sharing': Feature('Create and serve anonymous shares; revocation stays available.'),
    'analytics': Feature('Analytics page and JSON endpoint.'),
    'profile_editing': Feature('Profile update endpoint.'),
    'preferences_editing': Feature('Preference update endpoint.'),
    'backup_trigger': Feature('Protected manual backup HTTP endpoint.'),
    'backup_jobs': Feature('Replica backup copying, including direct and Celery entry points.'),
    'channel_failover': Feature('Read-only channel monitoring; automatic promotion remains disabled.'),
    'operational_alerts': Feature('Persist and optionally deliver superadmin operational alerts.'),
    'split_uploads': Feature('Stage 2: store large uploads as several Telegram messages (parts), '
                             'allowing files above 2 GiB up to UPLOAD_MAX_FILE_BYTES.', default=False),
    'download_login': Feature('Large downloads use their own Telegram login, so they do not block uploads or '
                              'each other. Needs `manage.py telegram_download_login` first.', default=False),
}


def enabled(name, *, context=None):
    """Resolve a global flag. Context is reserved for trusted scoped policy later."""
    feature = FEATURES[name]
    value = getattr(settings, 'FEATURE_FLAGS', {}).get(name, feature.default)
    if type(value) is not bool:
        raise ValueError(f'Feature {name} must be a boolean')
    return value


def disabled_response(name):
    return JsonResponse({
        'status': 'error', 'code': 'feature_disabled', 'feature': name,
        'error': 'This feature is disabled by the server administrator.',
    }, status=403)


ROUTE_FEATURES = {
    'signup': 'signup', 'signup_json': 'signup',
    'login': 'password_login', 'login_json': 'password_login',
    'google_auth_json': 'google_login', 'generate_api_key': 'api_key_creation',
    'upload_file': 'api_uploads', 'upload_file_session': 'dashboard_uploads',
    'create_resumable_upload': 'dashboard_uploads', 'resumable_upload_chunk': 'dashboard_uploads',
    'complete_resumable_upload': 'dashboard_uploads', 'file_library': 'file_listing',
    'api_create_resumable_upload': 'api_uploads', 'api_resumable_upload_chunk': 'api_uploads',
    'api_complete_resumable_upload': 'api_uploads',
    'upload_dedup_check': 'dashboard_uploads', 'api_upload_dedup_check': 'api_uploads',
    'retry_upload': 'upload_retry', 'list_files': 'file_listing',
    'uploaded_files_page_json': 'file_listing', 'view_file': 'file_view',
    'download_file': 'file_download', 'delete_file_api': 'file_deletion',
    'delete_file_session': 'file_deletion', 'analytics_page': 'analytics',
    'analytics_page_json': 'analytics', 'settings_profile_update': 'profile_editing',
    'settings_preferences_update': 'preferences_editing',
    'backup_dining_rooms': 'backup_trigger',
    'restore_file': 'file_restore', 'delete_replica': 'replica_deletion',
}


class FeatureMiddleware(MiddlewareMixin):
    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        name = ROUTE_FEATURES.get(match.url_name if match else None)
        if name and not enabled(name, context=request):
            return disabled_response(name)
        return None
