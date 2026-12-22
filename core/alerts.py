"""Durable, optional Telegram notifications for application-level failures.

This is intentionally not the availability monitor: an externally hosted probe
is still required because a dead application cannot deliver its own alert.
"""

import logging

import requests
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from core.features import enabled
from core.models import OperationalAlert
from core.telegram_utils import telegram_bot_api_url

logger = logging.getLogger(__name__)


def record_operational_alert(code, *, severity='warning', dedupe_key=None, detail=None):
    if not enabled('operational_alerts'):
        return None
    key = dedupe_key or code
    # Persist identifiers only. Provider exception text may contain signed URLs or bot tokens.
    detail = {key: value for key, value in (detail or {}).items()
              if key in {'job', 'upload_job_id', 'count'} and type(value) is int}
    try:
        with transaction.atomic():
            alert, created = OperationalAlert.objects.get_or_create(
                dedupe_key=key,
                defaults={'alert_code': code, 'severity': severity, 'detail': detail or {}},
            )
            if not created:
                OperationalAlert.objects.filter(pk=alert.pk).update(
                    occurrence_count=F('occurrence_count') + 1,
                    detail=detail,
                    delivered_at=None,
                    last_seen_at=timezone.now(),
                    resolved_at=None,
                )
                alert.refresh_from_db()
            return alert
    except IntegrityError:
        return OperationalAlert.objects.get(dedupe_key=key)


def deliver_operational_alert(alert):
    if not enabled('operational_alerts'):
        return False
    token = settings.TELEGRAM_ALERT_BOT_TOKEN
    chat_id = settings.SUPERADMIN_TELEGRAM_CHAT_ID
    if not token or not chat_id:
        return False
    text = (
        f'[TeleStore {alert.severity.upper()}] {alert.alert_code}\n'
        f'Occurrences: {alert.occurrence_count}'
    )
    try:
        response = requests.post(
            telegram_bot_api_url(token, 'sendMessage'),
            data={'chat_id': chat_id, 'text': text[:4000]},
            timeout=settings.OPERATIONAL_ALERT_HTTP_TIMEOUT,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        category = type(exc).__name__
        OperationalAlert.objects.filter(pk=alert.pk, occurrence_count=alert.occurrence_count).update(
            delivery_error=category)
        logger.warning('Operational alert delivery failed id=%s category=%s', alert.pk, category)
        return False
    OperationalAlert.objects.filter(pk=alert.pk, occurrence_count=alert.occurrence_count).update(
        delivered_at=timezone.now(), delivery_error='')
    return True
