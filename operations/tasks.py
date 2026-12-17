"""Queue-consumption heartbeat: real Celery delivery, never provider traffic."""
from celery import shared_task
from django.utils import timezone
from django.conf import settings
from .models import WorkerHeartbeat


def heartbeat_queues():
    return {getattr(settings, 'CELERY_TASK_DEFAULT_QUEUE', 'celery'),
            getattr(settings, 'TELEGRAM_SESSION_QUEUE', 'telegram-session')}


@shared_task(bind=True, ignore_result=True, name='operations.tasks.record_worker_heartbeat')
def record_worker_heartbeat(self):
    delivery = self.request.delivery_info or {}
    queue = delivery.get('routing_key')
    hostname = self.request.hostname
    if self.request.is_eager or queue not in heartbeat_queues() or not hostname:
        return {'status': 'not_recorded'}
    WorkerHeartbeat.objects.update_or_create(queue=queue[:100], defaults={
        'hostname': hostname[:255], 'observed_at': timezone.now()})
    return {'status': 'recorded', 'queue': queue[:100]}


@shared_task(ignore_result=True, name='operations.tasks.prune_platform_metrics')
def prune_platform_metrics():
    from django.core.management import call_command
    call_command('prune_request_metrics', days=90)
    call_command('prune_stream_metrics', days=90)
    return {'status': 'pruned', 'retention_days': 90}
