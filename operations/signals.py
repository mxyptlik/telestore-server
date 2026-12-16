import logging
from django.db import transaction, DatabaseError
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.conf import settings
from core.models import UploadJob
from .events import record_upload_completion
from .models import PlatformEvent

logger = logging.getLogger(__name__)


@receiver(post_save, sender=settings.AUTH_USER_MODEL, dispatch_uid='operations.signup')
def account_created(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        # Same transaction as account creation: rollback removes its event too.
        try:
            with transaction.atomic():
                PlatformEvent.objects.get_or_create(dedup_key=f'signup:{instance.pk}', defaults={
                    'event_type': 'signup', 'account_id': instance.pk, 'occurred_at': instance.date_joined,
                    'source': 'web',
                })
        except DatabaseError:
            logger.warning('Signup telemetry unavailable; migrate operations before serving traffic')


@receiver(post_save, sender=UploadJob, dispatch_uid='operations.upload_completion')
def upload_saved(sender, instance, raw=False, **kwargs):
    if not raw and instance.status == 'success' and instance.stored_file_id:
        # This write joins the finalization transaction. No on_commit gap or
        # pre-provider success event; the unique dedup key handles delivery twice.
        try:
            with transaction.atomic():
                record_upload_completion(instance)
        except DatabaseError:
            logger.warning('Upload telemetry unavailable; migrate operations before serving traffic')
