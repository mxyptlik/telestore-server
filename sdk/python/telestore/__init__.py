"""
telestore — Python client library for TeleStore.

Exposes :class:`TeleStoreClient` as the primary entry point plus all custom
exception classes and the :class:`UploadedFile` dataclass.

Example::

    import os
    from telestore import TeleStoreClient

    with TeleStoreClient(
        api_key=os.environ["TELESTORE_API_KEY"],
        base_url=os.environ["TELESTORE_BASE_URL"],
    ) as client:
        result = client.upload("photo.jpg")
        print(result.file_id)
"""

from .client import TeleStoreClient
from .exceptions import (
    AuthenticationError,
    FeatureDisabledError,
    DownloadError,
    FileSizeError,
    FileNotFoundError,
    ServerError,
    TeleStoreError,
    UploadError,
)
from .models import UploadedFile

__version__ = "0.2.3"

__all__ = [
    "TeleStoreClient",
    "UploadedFile",
    "TeleStoreError",
    "AuthenticationError",
    "FeatureDisabledError",
    "UploadError",
    "DownloadError",
    "FileSizeError",
    "FileNotFoundError",
    "ServerError",
]
