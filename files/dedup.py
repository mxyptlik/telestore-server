"""Optional "already stored?" check before an upload (feature flag, default off).

This is deliberately a *skip check*, not storage deduplication: a hit tells the
client that the same account already has a live file with these exact bytes,
so the client may skip sending them again. No new StoredFile shares an existing
Telegram message, so purge, replica removal and restore keep their one-file,
one-message assumptions and no reference counting is needed.

A match requires: same owner (and, for API keys, the same key, matching the
key's ``creating_key`` scope), a live file of the same size, and a successful
upload job whose verified staged bytes had this SHA-256.
"""
import re

from django.conf import settings

from core.models import StoredFile, UploadJob

_DIGEST = re.compile(r'[0-9a-f]{64}')


def enabled():
    return bool(getattr(settings, 'UPLOAD_DEDUP_CHECK_ENABLED', False))


def parse(payload):
    """Return (sha256, size) or raise ValueError."""
    if not isinstance(payload, dict):
        raise ValueError('A JSON object is required.')
    digest = payload.get('sha256')
    size = payload.get('size_bytes')
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest.lower()):
        raise ValueError('A valid SHA-256 digest is required.')
    if type(size) is not int or size < 1:
        raise ValueError('An integer size_bytes is required.')
    return digest.lower(), size


def find_existing(user, digest, size, api_key=None):
    files = StoredFile.objects.filter(
        uploader=user,
        size_bytes=size,
        upload_jobs__user=user,
        upload_jobs__status=UploadJob.STATUS_SUCCESS,
        upload_jobs__staged_object__sha256=digest,
    )
    if api_key is not None:
        files = files.filter(api_key=api_key)
    return files.order_by('-created_at', '-pk').first()
