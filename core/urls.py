from django.urls import path

from .usage import storage_usage

from .views import (
    serve_react_app,
    dashboard_home_json,
    api_key_page_json,
    client_library_docs_json,
    analytics_page_json,
    generate_api_key,
    delete_api_key,
)

urlpatterns = [
    path('', serve_react_app, name='home_page'),
    path('dashboard/', serve_react_app, name='dashboard_home'),
    path('dashboard/json/', dashboard_home_json, name='dashboard_home_json'),
    path('dashboard/usage/', serve_react_app, name='storage_usage_page'),
    path('dashboard/usage/json/', storage_usage, name='storage_usage_json'),
    path('dashboard/analytics/', serve_react_app, name='analytics_page'),
    path('dashboard/analytics/json/', analytics_page_json, name='analytics_page_json'),
    path('dashboard/settings/', serve_react_app, name='settings_page'),
    path('api-keys/', serve_react_app, name='api_keys'),
    path('api-keys/json/', api_key_page_json, name='api_keys_json'),
    path('docs/client-library/', serve_react_app, name='client_library_docs_page'),
    path('docs/client-library/json/', client_library_docs_json, name='client_library_docs_json'),
    path('api-key/generate/', generate_api_key, name='generate_api_key'),
    path('api-key/delete/', delete_api_key, name='delete_api_key'),
]
