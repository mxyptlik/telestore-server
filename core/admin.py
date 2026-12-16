from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import (User, Bot, TelegramChannel, DiningRoom, DiningRoomMember, APIKey,
                     StoredFile, UploadJob, BackupDestination, BackupRun, FileReplica, RecoveryEvent, OperationalAlert)

# Register your models here.
@admin.register(User)
class TeleStoreUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (('TeleStore profile', {'fields': ('full_name', 'google_subject')}),)
    readonly_fields = ('google_subject',)

admin.site.register(Bot)

admin.site.register(TelegramChannel)

admin.site.register(DiningRoom)

admin.site.register(DiningRoomMember)

admin.site.register(APIKey)

@admin.register(StoredFile)
class StoredFileAdmin(admin.ModelAdmin):
    list_display = ('file_id', 'original_filename', 'deleted_at', 'purged_at')
    readonly_fields = tuple(field.name for field in StoredFile._meta.fields)

    def get_queryset(self, request):
        return StoredFile.all_objects.all()

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

admin.site.register(UploadJob)

admin.site.register(BackupDestination)


class AuditAdmin(admin.ModelAdmin):
    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.register(BackupRun, AuditAdmin)
admin.site.register(FileReplica, AuditAdmin)
admin.site.register(RecoveryEvent, AuditAdmin)
admin.site.register(OperationalAlert, AuditAdmin)
