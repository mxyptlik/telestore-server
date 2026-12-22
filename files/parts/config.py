"""Settings and switches for split uploads (Stage 2)."""
from django.conf import settings

from core.features import enabled

SINGLE_MESSAGE_MAX_BYTES = 2 * 1024 ** 3


def split_enabled_for(user) -> bool:
    """Feature flag plus the optional per-account rollout list (UPLOAD_SPLIT_USERS)."""
    if not enabled('split_uploads'):
        return False
    from .hashing import fast_backend_available
    if not fast_backend_available() and not getattr(settings, 'UPLOAD_SPLIT_ALLOW_SLOW_HASH', False):
        return False
    rule = (getattr(settings, 'UPLOAD_SPLIT_USERS', '') or '').strip()
    if not rule:
        return True
    if user is None:
        return False
    if rule.lower() == 'superusers':
        return bool(user.is_superuser)
    allowed = {name.strip() for name in rule.split(',') if name.strip()}
    return user.get_username() in allowed


def part_size() -> int:
    return int(settings.UPLOAD_PART_SIZE_BYTES)


def part_window() -> int:
    return int(settings.UPLOAD_PART_WINDOW)


def lease_seconds() -> int:
    return int(settings.UPLOAD_PART_LEASE_SECONDS)


def max_attempts() -> int:
    return int(settings.UPLOAD_PART_MAX_ATTEMPTS)


def retry_delay(attempts: int) -> int:
    return min(int(settings.UPLOAD_PART_RETRY_MAX_SECONDS), 5 * 2 ** max(0, attempts - 1))


def max_file_bytes(user=None) -> int:
    """The largest upload this deployment accepts for this account.

    Above one Telegram message (2 GiB) only when split uploads are on for it.
    """
    configured = int(settings.UPLOAD_MAX_FILE_BYTES)
    if split_enabled_for(user):
        return configured
    return min(configured, SINGLE_MESSAGE_MAX_BYTES)
