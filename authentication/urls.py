from django.urls import path
from core.access import current_user
from .password_reset import request_password_reset, reset_password

from .views import (
    signup_view,
    login_view,
    logout_view,
    signup_json_view,
    login_json_view,
    google_auth_json_view,
    logout_json_view,
    session_status_view,
    csrf_cookie_view,
    settings_json_view,
    settings_profile_update_view,
    settings_password_update_view,
    settings_preferences_update_view,
    settings_revoke_session_view,
)

urlpatterns = [
    path('password-reset/request/', request_password_reset, name='password_reset_request'),
    path('password-reset/confirm/', reset_password, name='password_reset_confirm'),
    path('me/', current_user, name='current_user'),
    path('signup/', signup_view, name='signup'),
    path('login/', login_view, name='login'),
    path('logout/', logout_view, name='logout'),
    path('signup/json/', signup_json_view, name='signup_json'),
    path('login/json/', login_json_view, name='login_json'),
    path('google/json/', google_auth_json_view, name='google_auth_json'),
    path('logout/json/', logout_json_view, name='logout_json'),
    path('session/', session_status_view, name='session_status'),
    path('csrf/', csrf_cookie_view, name='csrf_cookie'),
    path('settings/json/', settings_json_view, name='settings_json'),
    path('settings/profile/', settings_profile_update_view, name='settings_profile_update'),
    path('settings/password/', settings_password_update_view, name='settings_password_update'),
    path('settings/preferences/', settings_preferences_update_view, name='settings_preferences_update'),
    path('settings/sessions/revoke/', settings_revoke_session_view, name='settings_revoke_session'),
]
