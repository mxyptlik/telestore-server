"""Small, typed platform sensors. Never store payloads, credentials or raw URLs."""
import uuid
from django.conf import settings
from django.db import models
from django.utils import timezone


class CollectionCoverage(models.Model):
    name = models.CharField(max_length=40, primary_key=True)
    started_at = models.DateTimeField(default=timezone.now)


class PlatformEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event_type = models.CharField(max_length=40, db_index=True)
    dedup_key = models.CharField(max_length=100, unique=True)
    account = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    received_at = models.DateTimeField(auto_now_add=True)
    source = models.CharField(max_length=10, default='system')
    bytes = models.PositiveBigIntegerField(default=0)


class AccountActivity(models.Model):
    account = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE)
    last_seen_at = models.DateTimeField(default=timezone.now, db_index=True)
    source = models.CharField(max_length=10)


class RequestMinute(models.Model):
    minute = models.DateTimeField(db_index=True)
    route = models.CharField(max_length=100)
    status_family = models.PositiveSmallIntegerField()
    count = models.PositiveBigIntegerField(default=0)
    total_ms = models.FloatField(default=0)
    max_ms = models.FloatField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['minute', 'route', 'status_family'], name='ops_request_minute_unique')]


class CommandReceipt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    # Exactly one target: an upload job, or one part of a split upload (which has
    # no job).
    job = models.ForeignKey('core.UploadJob', on_delete=models.PROTECT, null=True, blank=True)
    part = models.ForeignKey('core.StoredFilePart', on_delete=models.PROTECT, null=True, blank=True,
                             related_name='owner_commands')
    expected_version = models.PositiveBigIntegerField()
    reason = models.CharField(max_length=200)
    status = models.CharField(max_length=20, default='previewed')
    idempotency_key = models.CharField(max_length=64, blank=True)
    result = models.JSONField(default=dict, blank=True)
    outcome_code = models.CharField(max_length=50, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    executed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['actor', 'idempotency_key'],
            condition=~models.Q(idempotency_key=''), name='ops_actor_command_idempotency'),
            models.CheckConstraint(
                condition=models.Q(job__isnull=False, part__isnull=True) | models.Q(job__isnull=True, part__isnull=False),
                name='ops_command_one_target')]


class WorkerHeartbeat(models.Model):
    queue = models.CharField(max_length=100, primary_key=True)
    hostname = models.CharField(max_length=255)
    observed_at = models.DateTimeField(default=timezone.now)


class StreamMinute(models.Model):
    minute = models.DateTimeField(db_index=True)
    source = models.CharField(max_length=10, choices=[('web', 'Web'), ('sdk', 'SDK'), ('share', 'Public share')])
    mode = models.CharField(max_length=10, choices=[('download', 'Download'), ('view', 'Inline view')])
    is_range = models.BooleanField(default=False)
    completed = models.PositiveBigIntegerField(default=0)
    aborted = models.PositiveBigIntegerField(default=0)
    failed = models.PositiveBigIntegerField(default=0)
    server_yielded_bytes = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['minute', 'source', 'mode', 'is_range'], name='ops_stream_minute_unique')]
