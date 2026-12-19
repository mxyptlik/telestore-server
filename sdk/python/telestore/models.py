"""
Data models returned by the TeleStore client.
"""
from dataclasses import dataclass


@dataclass
class UploadedFile:
    """
    Represents a file that has been successfully uploaded to TeleStore.

    Attributes
    ----------
    file_id:
        Opaque identifier assigned by TeleStore. Store it to retrieve, share
        or delete the file later.
    view_url:
        URL that serves the file inline. Files are private by default, so the
        URL requires the owner's API key or session unless the file has been
        shared with :meth:`TeleStoreClient.share`.
    download_url:
        URL that serves the file as an attachment. The same access rules as
        ``view_url`` apply.
    original_filename:
        The filename that was used when uploading the file.
    size_bytes:
        Size of the uploaded content in bytes.
    mime_type:
        MIME type detected at upload time (e.g. ``"image/jpeg"``,
        ``"application/json"``).
    """

    file_id: str
    view_url: str
    download_url: str
    original_filename: str
    size_bytes: int
    mime_type: str
