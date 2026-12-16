"""Legacy Celery names retained for existing schedulers."""
from celery import shared_task


@shared_task
def check_channel_status():
    from core.backup import check_channel_status as inspect
    return inspect()


@shared_task
def perform_scheduled_backups():
    from core.tasks import schedule_replica_backup
    return schedule_replica_backup()
