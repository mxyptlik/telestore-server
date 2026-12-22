from django.urls import path
from . import views, backup_views

urlpatterns = [
    path('backups/', backup_views.backups, name='ops_backups'),
    path('analytics/overview/', views.overview, name='ops_overview'),
    path('analytics/timeseries/', views.timeseries, name='ops_timeseries'),
    path('users/', views.users, name='ops_users'),
    path('uploads/summary/', views.uploads, name='ops_uploads'),
    path('downloads/summary/', views.downloads, name='ops_downloads'),
    path('uploads/failed/', views.failed_uploads, name='ops_failed_uploads'),
    path('uploads/parked-parts/', views.parked_parts, name='ops_parked_parts'),
    path('services/', views.services, name='ops_services'),
    path('incidents/', views.incidents, name='ops_incidents'),
    path('audit/', views.audit, name='ops_audit'),
    path('commands/retry/preview/', views.retry_preview, name='ops_retry_preview'),
    path('commands/retry/execute/', views.retry_execute, name='ops_retry_execute'),
    path('commands/retry-part/preview/', views.part_retry_preview, name='ops_part_retry_preview'),
    path('commands/retry-part/execute/', views.part_retry_execute, name='ops_part_retry_execute'),
    path('commands/<uuid:receipt_id>/', views.command_status, name='ops_command_status'),
]
