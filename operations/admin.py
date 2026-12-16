from django.contrib import admin
from .models import PlatformEvent, AccountActivity, RequestMinute, CollectionCoverage, CommandReceipt, WorkerHeartbeat, StreamMinute


class ReadOnlyOwnerAdmin(admin.ModelAdmin):
    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


for model in (PlatformEvent, AccountActivity, RequestMinute, CollectionCoverage, CommandReceipt, WorkerHeartbeat, StreamMinute):
    admin.site.register(model, ReadOnlyOwnerAdmin)
