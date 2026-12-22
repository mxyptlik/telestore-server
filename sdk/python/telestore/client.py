"""
TeleStore Python client.

The :class:`TeleStoreClient` class is the single entry point for all
operations against the TeleStore REST API.
"""
from __future__ import annotations

import json as _json
import hashlib
import math
import re
import threading
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import os
import tempfile
import mimetypes
from uuid import UUID, uuid4
from contextlib import ExitStack
from io import BytesIO
from requests_toolbelt.multipart.encoder import MultipartEncoder
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from typing import IO, Any, Callable, Dict, Iterator, List, Optional, Union, cast

import requests

from .exceptions import (
    AuthenticationError,
    FeatureDisabledError,
    DownloadError,
    FileSizeError,
    ServerError,
    UploadError,
    TeleStoreError,
)
from .adaptive import AdaptiveController, parse_retry_after, take_window_piece
from .models import UploadedFile
from .utils import detect_mime_type, get_file_size

# 2 GiB — the largest file stored as one Telegram message.
_MAX_FILE_SIZE: int = 2 * 1024 ** 3
# Resumable uploads above _MAX_FILE_SIZE ask the server to store the file in
# parts (servers with split uploads enabled; others reject the size). The
# server's own limit (UPLOAD_MAX_FILE_BYTES) is reported in its error.
_MAX_SPLIT_FILE_SIZE: int = 1024 ** 4
# How long a split upload may wait for the server's part window to move, and
# for the server to finish storing parts after the last byte.
_SPLIT_STALL_SECONDS = 15 * 60

# Chunk size used when streaming download responses.
_DOWNLOAD_CHUNK_SIZE: int = 8192
_RESUMABLE_CHUNK_SIZE = 8 * 1024 ** 2
_RESUMABLE_ATTEMPTS = 3
# Consecutive retryable chunk failures tolerated by the parallel path.
_PARALLEL_FAILURE_LIMIT = 8
# How long chunks may wait while the account's other uploads use its share.
_USER_BUSY_SECONDS = 15 * 60


def _missing_ranges(ranges, size):
    """Byte ranges of ``[0, size)`` not covered by the server's received ranges."""
    missing, cursor = [], 0
    try:
        merged = sorted((int(start), int(end)) for start, end in ranges or [])
    except (TypeError, ValueError):
        merged = []
    for start, end in merged:
        if start > cursor:
            missing.append([cursor, min(start, size)])
        cursor = max(cursor, end)
    if cursor < size:
        missing.append([cursor, size])
    return [item for item in missing if item[0] < item[1]]


def _origin(url):
    parsed = urlsplit(url)
    default_port = {"http": 80, "https": 443}.get(parsed.scheme)
    return parsed.scheme, parsed.hostname, parsed.port or default_port


class _ApiSession(requests.Session):
    def get_redirect_target(self, response):
        target = super().get_redirect_target(response)
        if target and _origin(urljoin(response.url, target)) != _origin(response.url):
            raise requests.exceptions.InvalidURL("Refusing to redirect an authenticated request to another origin.")
        return target


def _partial_path(destination, url):
    identity = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return destination.with_name(f".telestore-{identity}-{hashlib.sha256(destination.name.encode()).hexdigest()[:16]}.part")


def _content_digest(response):
    etag = response.headers.get("ETag", "")
    match = re.fullmatch(r'"(?:sha256-)?([a-fA-F0-9]{64})"', etag)
    return match.group(1).lower() if match else None


def _verify_download(path, expected_hash):
    hasher = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    if hasher.hexdigest() != expected_hash:
        raise DownloadError("Downloaded bytes do not match the server content digest.")


class TeleStoreClient:
    """
    Synchronous HTTP client for the TeleStore file-storage API.

    TeleStore stores files inside Telegram channels and exposes them through
    a REST API.  API-key requests can upload, list, download, delete, and
    manage sharing for files they own.  Files are private by default; public
    browser access must be enabled per file.

    Parameters
    ----------
    api_key:
        Your TeleStore API key.  Generate one at
        ``https://telestore.onrender.com/api-keys/``.
    base_url:
        Root URL of the TeleStore server.  Defaults to the hosted instance at
        ``https://telestore.onrender.com``.  Trailing slashes are stripped
        automatically.
    timeout:
        Request timeout in seconds.  Defaults to 120 s — large file uploads
        (>50 MB) route through a slower Telethon path on the server side and
        need a generous timeout.

    Raises
    ------
    :exc:`~telestore.exceptions.AuthenticationError`
        Immediately, if *api_key* is empty or whitespace-only.
    """

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://telestore.onrender.com",
        timeout: int = 120,
        poll_interval: float = 2,
        upload_wait_timeout: Optional[float] = 600,
    ) -> None:
        if not api_key or not api_key.strip():
            raise AuthenticationError(
                "api_key must be a non-empty string. "
                "Generate one at https://telestore.onrender.com/api-keys/"
            )

        self._api_key = api_key
        self.base_url: str = base_url.rstrip("/")
        self.timeout: int = timeout
        self.poll_interval = poll_interval
        self.upload_wait_timeout = upload_wait_timeout

        self._session = _ApiSession()
        self._session.headers.update({"x-api-key": self._api_key})

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _raise_for_response(self, response: requests.Response, error_class: type) -> None:
        """
        Inspect *response* and raise an appropriate exception if it indicates
        a failure.  Should be called after every API request.

        Parameters
        ----------
        response:
            The :class:`requests.Response` to inspect.
        error_class:
            The exception class to raise for generic/non-status errors
            (e.g. :exc:`~telestore.exceptions.UploadError`).
        """
        if response.status_code == 403:
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            if isinstance(payload, dict) and payload.get('code') == 'feature_disabled':
                raise FeatureDisabledError(
                    payload.get('error') or 'Feature disabled', feature=payload.get('feature'))
        if response.status_code == 401:
            raise AuthenticationError(
                "Request rejected: invalid or missing API key (HTTP 401)."
            )

        if response.status_code == 404:
            from .exceptions import FileNotFoundError as _FNF  # local import avoids shadowing built-in
            request_url = getattr(getattr(response, "request", None), "url", "unknown URL")
            raise _FNF(
                f"The requested resource at {request_url} was not found on the TeleStore server (HTTP 404)."
            )

        if response.status_code >= 500:
            try:
                payload = response.json()
                detail = payload.get("error") or payload.get("detail") or response.text
            except Exception:
                detail = response.text or "(no message)"
            raise ServerError(
                f"TeleStore server error (HTTP {response.status_code}): {detail}"
            )

        if not response.ok:
            # Try to extract a message from the JSON error body.
            try:
                payload = response.json()
                msg = payload.get("error") or payload.get("detail") or response.text
            except Exception:
                msg = response.text or f"HTTP {response.status_code}"
            raise error_class(msg)

    # ------------------------------------------------------------------
    # Core methods
    # ------------------------------------------------------------------

    def _build_uploaded_file(self, payload: Dict[str, Any], filename: str, size: int, mime: str) -> UploadedFile:
        return UploadedFile(
            file_id=payload["file_id"],
            view_url=payload["view_url"],
            download_url=payload["download_url"],
            original_filename=payload.get("original_filename") or filename,
            size_bytes=int(payload.get("size_bytes") or size),
            mime_type=payload.get("mime_type") or mime,
        )

    def _post_upload(self, source, filename, *, asynchronous=False, require_image=False, idempotency_key=None):
        try:
            key = str(uuid4() if idempotency_key is None else UUID(idempotency_key))
        except (ValueError, TypeError, AttributeError) as exc:
            raise UploadError('The upload key must be a UUID string.') from exc
        size = get_file_size(source)
        if size > _MAX_FILE_SIZE:
            raise FileSizeError("File exceeds the maximum allowed size (2 GiB).")
        with ExitStack() as resources:
            if isinstance(source, (str, Path)):
                stream = resources.enter_context(open(source, 'rb'))
                derived_name = Path(source).name
            elif isinstance(source, (bytes, bytearray)):
                stream = resources.enter_context(BytesIO(source))
                derived_name = 'upload'
            else:
                stream = source
                original_position = stream.tell()
                resources.callback(stream.seek, original_position)
                derived_name = Path(str(getattr(source, 'name', 'upload'))).name
            stream.seek(0)
            sample = stream.read(2048)
            stream.seek(0)
            effective_filename = filename or derived_name
            mime = detect_mime_type(sample)
            if mime == 'application/octet-stream':
                mime = mimetypes.guess_type(effective_filename)[0] or mime
            if require_image and not mime.startswith('image/'):
                raise UploadError(f"Expected an image but detected MIME type {mime!r}.")
            body = MultipartEncoder(fields={'file': (effective_filename, stream, mime)})
            try:
                response = self._session.post(
                    f'{self.base_url}/files/upload/', data=body,
                    headers={'Content-Type': body.content_type, 'Idempotency-Key': key},
                    params={'async': 'true'} if asynchronous else None,
                    timeout=self.timeout)
            except requests.RequestException as exc:
                raise UploadError('Upload request failed. Retry with the same upload key.',
                                  idempotency_key=key) from exc
            try:
                try:
                    self._raise_for_response(response, UploadError)
                except ServerError as exc:
                    exc.idempotency_key = key
                    raise
                try:
                    payload = response.json()
                    if not isinstance(payload, dict):
                        raise ValueError('Expected an upload object')
                    if response.status_code == 202 or payload.get('status') == 'pending':
                        task_id = payload.get('task_id')
                        if not isinstance(task_id, str) or not task_id:
                            raise ValueError('Expected an accepted upload task ID')
                except ValueError as exc:
                    raise UploadError('Upload response was invalid. Check its status using the upload key.',
                                      idempotency_key=key) from exc
                return payload, size, effective_filename, mime
            finally:
                response.close()

    def _wait_for_upload(self, task_id: str, filename: str, size: int, mime: str) -> UploadedFile:
        deadline = None if self.upload_wait_timeout is None else time.monotonic() + self.upload_wait_timeout
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                raise UploadError(f"Upload did not finish within {self.upload_wait_timeout} seconds.", task_id=task_id)

            try:
                status = self.get_upload_status(task_id)
            except (UploadError, ServerError, AuthenticationError, requests.RequestException) as exc:
                raise UploadError("Could not check the accepted upload. Resume using its task ID.", task_id=task_id) from exc
            if status.get("status") == "success":
                try:
                    return self._build_uploaded_file(status, filename, size, mime)
                except (KeyError, TypeError, ValueError) as exc:
                    raise UploadError('The completed upload response was invalid. Check again using its task ID.',
                                      task_id=task_id, upload_id=status.get('upload_id')) from exc
            if status.get('requires_review') or status.get('phase') == 'review_required':
                raise UploadError("The storage outcome requires review before any retry.",
                                  task_id=task_id, upload_id=status.get('upload_id'))
            if status.get("status") == "failed":
                raise UploadError(status.get("error") or "Upload processing failed.",
                                  task_id=task_id, upload_id=status.get('upload_id'))

            try:
                server_delay = float(status.get('next_poll_after_seconds', 0))
            except (TypeError, ValueError, OverflowError):
                server_delay = 0
            if not math.isfinite(server_delay):
                server_delay = 0
            delay = max(self.poll_interval, min(server_delay, 60))
            if deadline is not None:
                delay = min(delay, max(0, deadline - time.monotonic()))
            time.sleep(delay)

    def upload(
        self,
        source: Union[str, Path, bytes, IO[bytes]],
        filename: Optional[str] = None,
        *,
        idempotency_key: Optional[str] = None,
    ) -> UploadedFile:
        """
        Upload a file to TeleStore.

        *source* may be:

        * A **filesystem path** (``str`` or :class:`pathlib.Path`)
        * Raw **bytes**
        * A **file-like object** (anything with a ``.read()`` method)

        Parameters
        ----------
        source:
            The content to upload.
        filename:
            Override the filename sent to TeleStore.  When omitted the name
            is derived from the path or the ``name`` attribute of the
            file-like object.  Falls back to ``"upload"`` if neither is
            available.
        idempotency_key:
            Optional UUID string for replaying an interrupted request with the
            same key, filename and bytes. Current servers return the original
            job for a matching replay.

        Returns
        -------
        UploadedFile
            Metadata returned by TeleStore plus locally detected ``mime_type``
            and ``size_bytes``.

        Raises
        ------
        :exc:`~telestore.exceptions.FileSizeError`
            If the source exceeds 2 GiB.
        :exc:`~telestore.exceptions.AuthenticationError`
            If the API key is rejected (HTTP 401).
        :exc:`~telestore.exceptions.UploadError`
            For any other upload failure.
        """
        payload, size, effective_filename, mime = self._post_upload(source, filename, idempotency_key=idempotency_key)
        if payload.get("status") == "pending" and payload.get("task_id"):
            return self._wait_for_upload(payload["task_id"], effective_filename, size, mime)
        return self._build_uploaded_file(payload, effective_filename, size, mime)

    def upload_async(
        self,
        source: Union[str, Path, bytes, IO[bytes]],
        filename: Optional[str] = None,
        *,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Stage a file and return the pending upload job without polling."""
        payload, _size, _name, _mime = self._post_upload(
            source, filename, asynchronous=True, idempotency_key=idempotency_key,
        )
        return cast(Dict[str, Any], payload)

    def _post_resumable_upload(self, source, filename, idempotency_key, chunk_size, *, parallel=True,
                               max_parallel_chunks=None, progress=None, split=False):
        """Submit bounded chunks against one durable server receipt.

        When the server advertises parallel chunks and ``parallel`` is true,
        chunks are sent concurrently with adaptive concurrency and chunk size;
        otherwise (older servers, ``parallel=False``) chunks go one at a time.
        """
        try:
            key = str(uuid4() if idempotency_key is None else UUID(idempotency_key))
        except (ValueError, TypeError, AttributeError) as exc:
            raise UploadError('The upload key must be a UUID string.') from exc
        adaptive_size = chunk_size is None
        if adaptive_size:
            chunk_size = _RESUMABLE_CHUNK_SIZE
        if type(chunk_size) is not int or not 1 <= chunk_size <= _RESUMABLE_CHUNK_SIZE:
            raise ValueError('chunk_size must be an integer between 1 byte and 8 MiB.')
        if max_parallel_chunks is not None and (type(max_parallel_chunks) is not int or max_parallel_chunks < 1):
            raise ValueError('max_parallel_chunks must be a positive integer.')
        if max_parallel_chunks == 1:
            parallel = False
        if type(split) is not bool:
            raise ValueError('split must be True or False.')
        size = get_file_size(source)
        if not split and not 0 < size <= _MAX_FILE_SIZE:
            raise FileSizeError('Choose a file between 1 byte and 2 GiB, or pass split=True '
                                'to a server that stores large files in parts.')
        if split and not 0 < size <= _MAX_SPLIT_FILE_SIZE:
            raise FileSizeError('Choose a file between 1 byte and 1 TiB.')
        if split:
            parallel = True
        endpoint = f'{self.base_url}/files/upload/api/resumable/'

        def fail(message):
            return UploadError(message, idempotency_key=key)

        def checked_response(response):
            try:
                self._raise_for_response(response, UploadError)
                return response.json()
            except ValueError as exc:
                raise fail('Invalid resumable upload response.') from exc
            except TeleStoreError as exc:
                exc.idempotency_key = key
                raise

        def integer(value):
            if type(value) is int:
                return value
            if isinstance(value, str) and value.isascii() and value.isdecimal():
                return int(value)
            raise ValueError('Expected an integer.')

        def receipt(value, receipt_id=None):
            try:
                if not isinstance(value, dict) or not isinstance(value['upload_id'], str):
                    raise ValueError()
                identifier = str(UUID(value['upload_id']))
                offset = integer(value['offset'])
                limit = integer(value['chunk_max_bytes'])
                if (receipt_id and identifier != receipt_id or integer(value['size_bytes']) != size
                        or value['sha256'] != digest or not 0 <= offset <= size or limit <= 0
                        or value['status'] not in ('receiving', 'finalizing', 'completed', 'expired', 'failed')):
                    raise ValueError()
                if value.get('chunk_mode') == 'split':
                    if value['status'] == 'completed' and not isinstance(value.get('file_id'), str):
                        raise ValueError()
                elif value['status'] == 'failed':
                    raise ValueError()
                elif value['status'] == 'completed':
                    if (offset != size or not isinstance(value.get('task_id'), str)
                            or not value['task_id'] or integer(value['job_id']) <= 0):
                        raise ValueError()
                return {**value, 'upload_id': identifier, 'offset': offset, 'chunk_max_bytes': limit}
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                raise fail('The upload receipt did not match the requested file.') from exc

        def pending(value):
            task_id = None
            try:
                if not isinstance(value, dict):
                    raise ValueError()
                task_id = value['task_id']
                job_id = integer(value['job_id'] if value.get('status') == 'completed' else value['upload_id'])
                if not isinstance(task_id, str) or not task_id or job_id <= 0:
                    raise ValueError()
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                raise UploadError('The completion response was invalid. Check the original upload key.',
                                  idempotency_key=key,
                                  task_id=task_id if isinstance(task_id, str) and task_id else None) from exc
            return {'status': 'pending', 'task_id': task_id, 'upload_id': job_id, 'idempotency_key': key}

        def lookup(identifier):
            try:
                with self._session.head(f'{endpoint}{identifier}/', timeout=self.timeout) as response:
                    if response.status_code != 204:
                        checked_response(response)
                        raise fail('Expected a receipt status response.')
                    headers = response.headers
                    return receipt({
                        'upload_id': identifier, 'offset': headers.get('Upload-Offset'),
                        'size_bytes': headers.get('Upload-Length'), 'status': headers.get('Upload-Status'),
                        'task_id': headers.get('Upload-Task-Id'), 'job_id': headers.get('Upload-Job-Id'),
                        'chunk_max_bytes': headers.get('Upload-Chunk-Max-Bytes'), 'sha256': headers.get('Upload-SHA256'),
                    }, identifier)
            except requests.RequestException as exc:
                raise fail('Could not verify receipt status. Retry with the same upload key.') from exc

        def recoverable(status):
            return status in (408, 429) or status >= 500

        def detail(identifier):
            try:
                with self._session.get(f'{endpoint}{identifier}/', timeout=self.timeout) as response:
                    return receipt(checked_response(response), identifier)
            except requests.RequestException as exc:
                raise fail('Could not verify receipt status. Retry with the same upload key.') from exc

        def report(sent):
            if progress is not None:
                progress(min(sent, size), size)

        with ExitStack() as resources:
            if isinstance(source, (str, Path)):
                stream = resources.enter_context(open(source, 'rb'))
                derived_name = Path(source).name
            elif isinstance(source, (bytes, bytearray)):
                stream = resources.enter_context(BytesIO(source))
                derived_name = 'upload'
            else:
                stream = source
                resources.callback(stream.seek, stream.tell())
                derived_name = Path(str(getattr(source, 'name', 'upload'))).name
            stream.seek(0)
            sample = stream.read(2048)
            stream.seek(0)
            effective_filename = (filename or derived_name).replace('\\', '/').rsplit('/', 1)[-1].strip()
            if (not effective_filename or effective_filename in ('.', '..') or len(effective_filename) > 255
                    or not effective_filename.isprintable()):
                raise fail('Supply a valid printable filename.')
            mime = detect_mime_type(sample)
            if mime == 'application/octet-stream':
                mime = mimetypes.guess_type(effective_filename)[0] or mime
            def read_exact(offset, length):
                try:
                    stream.seek(offset)
                    data = stream.read(length)
                    if len(data) < length:
                        pieces = bytearray(data)
                        while len(pieces) < length:
                            part = stream.read(length - len(pieces))
                            if not part:
                                break
                            pieces.extend(part)
                        data = bytes(pieces)
                except OSError as exc:
                    raise fail('Could not read the source. Retry with the same upload key.') from exc
                if len(data) != length:
                    raise fail('The source changed during upload.')
                return data

            hasher = hashlib.sha256()
            counted = 0
            while data := stream.read(chunk_size):
                counted += len(data)
                if counted > size or len(data) > chunk_size:
                    raise fail('The source changed while computing its SHA-256.')
                hasher.update(data)
            if counted != size:
                raise fail('The source changed while computing its SHA-256.')
            digest = hasher.hexdigest()

            # A lost creation response is retried with exactly the same UUID and
            # fingerprint, so a second receipt is never allocated for this call.
            for attempt in range(_RESUMABLE_ATTEMPTS):
                try:
                    body = {'filename': effective_filename, 'size_bytes': size, 'mime_type': mime, 'sha256': digest}
                    if parallel:
                        body['parallel'] = True  # Older servers ignore this and stay sequential.
                    if split:
                        body['split'] = True
                    with self._session.post(endpoint, json=body, headers={'Idempotency-Key': key},
                                            timeout=self.timeout) as response:
                        if response.status_code in (200, 201):
                            current = receipt(checked_response(response))
                            break
                        if not recoverable(response.status_code) or attempt == _RESUMABLE_ATTEMPTS - 1:
                            checked_response(response)
                            raise fail('Unexpected receipt creation response.')
                except requests.RequestException as exc:
                    if attempt == _RESUMABLE_ATTEMPTS - 1:
                        raise fail('Could not create the receipt. Retry with the same upload key.') from exc
            identifier = current['upload_id']
            if split and size > _MAX_FILE_SIZE and current.get('chunk_mode') != 'split':
                raise fail('This server cannot store files larger than 2 GiB.')
            if parallel and current.get('chunk_mode') in ('parallel', 'split') and current['status'] == 'receiving':
                current = self._send_parallel_chunks(
                    current, size=size, endpoint=endpoint, read_exact=read_exact, receipt=receipt,
                    detail=detail, fail=fail, report=report, chunk_limit=None if adaptive_size else chunk_size,
                    max_parallel_chunks=max_parallel_chunks, key=key)
            no_progress = 0
            rewinds = 0
            if current.get('chunk_mode') == 'split':
                return self._finish_split_upload(current, size=size, endpoint=endpoint, detail=detail,
                                                 fail=fail, key=key), size, effective_filename, mime
            while True:
                if current['status'] == 'completed':
                    return pending(current), size, effective_filename, mime
                if current['status'] == 'expired':
                    raise fail('The upload receipt expired. Check the original upload key.')
                offset = current['offset']
                if offset == size:
                    try:
                        with self._session.post(f'{endpoint}{identifier}/complete/', timeout=self.timeout) as response:
                            if response.status_code == 202:
                                value = checked_response(response)
                                if not isinstance(value, dict):
                                    raise fail('Unexpected upload completion response.')
                                if value.get('status') == 'completed':
                                    value = receipt(value, identifier)
                                elif value.get('status') != 'pending':
                                    raise fail('Unexpected upload completion response.')
                                return pending(value), size, effective_filename, mime
                            if response.status_code == 409:
                                try:
                                    conflict = response.json()
                                except ValueError:
                                    raise fail('The completion conflict response was invalid.') from None
                                if not isinstance(conflict, dict) or ('code' in conflict or 'offset' not in conflict):
                                    checked_response(response)
                                else:
                                    receipt(conflict, identifier)
                            elif not recoverable(response.status_code):
                                checked_response(response)
                                raise fail('Unexpected upload completion response.')
                    except requests.RequestException:
                        pass
                    current = lookup(identifier)
                elif current['status'] == 'receiving':
                    length = min(chunk_size, current['chunk_max_bytes'], size - offset)
                    data = read_exact(offset, length)
                    try:
                        with self._session.patch(f'{endpoint}{identifier}/', data=data, headers={
                            'Content-Type': 'application/offset+octet-stream', 'Upload-Offset': str(offset),
                        }, timeout=self.timeout) as response:
                            if response.status_code == 200:
                                current = receipt(checked_response(response), identifier)
                                if current['offset'] != offset + length:
                                    raise fail('Unexpected offset after an acknowledged chunk.')
                                report(current['offset'])
                            elif response.status_code == 409:
                                try:
                                    conflict = response.json()
                                except ValueError:
                                    raise fail('The chunk conflict response was invalid.') from None
                                if not isinstance(conflict, dict) or 'code' in conflict or 'offset' not in conflict:
                                    checked_response(response)
                                else:
                                    receipt(conflict, identifier)
                                current = lookup(identifier)
                            elif recoverable(response.status_code):
                                current = lookup(identifier)
                            else:
                                checked_response(response)
                                raise fail('Unexpected chunk response.')
                    except requests.RequestException:
                        current = lookup(identifier)
                else:
                    raise fail('The server is finalizing a receipt that does not contain all bytes.')

                if current['status'] == 'completed':
                    continue
                if current['offset'] < offset:
                    rewinds += 1
                    if rewinds >= _RESUMABLE_ATTEMPTS:
                        raise fail('Receipt offset repeatedly regressed. Retry using the same upload key and file.')
                no_progress = 0 if current['offset'] > offset else no_progress + 1
                if no_progress >= _RESUMABLE_ATTEMPTS:
                    raise fail('Upload did not advance. Retry using the same upload key and file.')

    def _send_parallel_chunks(self, current, *, size, endpoint, read_exact, receipt, detail, fail, report,
                              chunk_limit, max_parallel_chunks, key):
        """Send every missing range of a parallel receipt with adaptive concurrency.

        Bytes are read on the calling thread (so any file-like source is safe);
        each worker thread uses its own HTTP session. Returns the latest receipt;
        the caller then completes the upload exactly as in the sequential path.
        """
        identifier = current['upload_id']
        url = f'{endpoint}{identifier}/'

        def as_int(value, default):
            return value if type(value) is int and value > 0 else default

        server_limit = as_int(current.get('chunk_max_bytes'), _RESUMABLE_CHUNK_SIZE)
        controller = AdaptiveController(
            server_max_parallel=as_int(current.get('max_parallel_chunks'), 1),
            max_parallel=max_parallel_chunks,
            chunk_max_bytes=server_limit if chunk_limit is None else min(chunk_limit, server_limit),
        )
        local = threading.local()
        sessions = []
        sessions_lock = threading.Lock()

        def session():
            if getattr(local, 'session', None) is None:
                worker = _ApiSession()
                worker.headers.update(self._session.headers)
                for prefix, adapter in self._session.adapters.items():
                    worker.mount(prefix, adapter)
                local.session = worker
                with sessions_lock:
                    sessions.append(worker)
            return local.session

        def put(start, data):
            began = time.monotonic()
            try:
                response = session().patch(url, data=data, headers={
                    'Content-Type': 'application/offset+octet-stream', 'Upload-Offset': str(start),
                }, timeout=self.timeout)
            except requests.Timeout:
                return 'timeout', None, time.monotonic() - began
            except requests.RequestException:
                return 'network', None, time.monotonic() - began
            try:
                response.content  # Read fully so the connection is released.
            finally:
                response.close()
            return response.status_code, response, time.monotonic() - began

        refreshes = 0
        busy_deadline = time.monotonic() + _USER_BUSY_SECONDS
        split = current.get('chunk_mode') == 'split'
        window = {'end': None, 'wait': None, 'blocked': False}
        stall_deadline = time.monotonic() + _SPLIT_STALL_SECONDS
        last_received = -1

        def window_end_of(value):
            end = value.get('window_end') if split else None
            return end if type(end) is int and end >= 0 else None

        while True:
            missing = deque(_missing_ranges(current.get('received_ranges'), size))
            sent = size - sum(end - start for start, end in missing)
            report(sent)
            retry = deque()
            futures = {}
            failures = 0
            refresh = False
            window.update(end=window_end_of(current), wait=None, blocked=False)

            def take():
                if retry:
                    return retry.popleft()
                if not missing:
                    return None
                if split:
                    # Lowest offsets first, never past the server's part window.
                    piece, remaining = take_window_piece(
                        list(missing), window['end'], controller.next_chunk_size(missing[0][1] - missing[0][0]))
                    if piece is None:
                        window['blocked'] = True
                        return None
                    missing.clear()
                    missing.extend(remaining)
                    return piece
                start, end = missing[0]
                length = controller.next_chunk_size(end - start)
                if start + length >= end:
                    missing.popleft()
                    return start, end
                missing[0] = [start + length, end]
                return start, start + length

            pool = ThreadPoolExecutor(max_workers=controller.max_concurrency,
                                      thread_name_prefix='telestore-upload')
            try:
                while True:
                    pause = controller.delay()
                    while not pause and not refresh and len(futures) < controller.concurrency:
                        piece = take()
                        if piece is None:
                            break
                        start, end = piece
                        futures[pool.submit(put, start, read_exact(start, end - start))] = piece
                    if not futures:
                        if pause and (retry or missing) and not refresh:
                            time.sleep(pause)
                            continue
                        break
                    done, _ = wait(futures, timeout=pause or None, return_when=FIRST_COMPLETED)
                    for future in done:
                        start, end = futures.pop(future)
                        status, response, elapsed = future.result()
                        body = None
                        if response is not None:
                            try:
                                body = response.json()
                            except ValueError:
                                body = None
                        code = body.get('code') if isinstance(body, dict) else None
                        if status == 200:
                            current = receipt(body, identifier)
                            if split:
                                window['end'] = window_end_of(current)
                            controller.on_success(end - start, elapsed)
                            failures = 0
                            busy_deadline = time.monotonic() + _USER_BUSY_SECONDS
                            sent += end - start
                            controller.record_progress(sent)
                            report(sent)
                            continue
                        if split and status == 429 and code == 'part_window_full':
                            # Not congestion: the server is still storing earlier parts.
                            window['blocked'] = True
                            window['wait'] = parse_retry_after(response.headers.get('Retry-After'))
                            missing.appendleft([start, end])
                            refresh = True
                            continue
                        retryable = (status in ('timeout', 'network') or code in (
                            'range_in_flight', 'too_many_parallel_chunks', 'receipt_busy')
                            or (type(status) is int and (status in (408, 429) or status >= 500)))
                        if retryable:
                            if code == 'too_many_user_chunks':
                                # Other uploads of this account are using its share: wait for a turn.
                                gave_up = time.monotonic() >= busy_deadline
                            else:
                                failures += 1
                                gave_up = failures > _PARALLEL_FAILURE_LIMIT
                            if gave_up:
                                raise fail('Upload did not advance. Retry using the same upload key and file.')
                            retry.append((start, end))
                            controller.on_failure(
                                retry_after=parse_retry_after(response.headers.get('Retry-After'))
                                if response is not None else None,
                                timeout=status == 'timeout')
                            continue
                        if status in (409, 410):
                            # Finalized, reset or expired elsewhere: re-read authoritative state.
                            refresh = True
                            continue
                        try:
                            self._raise_for_response(response, UploadError)
                        except TeleStoreError as exc:
                            exc.idempotency_key = key
                            raise
                        raise fail('Unexpected chunk response.')
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
            finally:
                pool.shutdown(wait=True)
                for worker in sessions:
                    worker.close()
                sessions.clear()
            if split and (window['blocked'] or refresh) and missing:
                received = current.get('received_bytes')
                if received != last_received:
                    last_received = received
                    stall_deadline = time.monotonic() + _SPLIT_STALL_SECONDS
                elif time.monotonic() >= stall_deadline:
                    raise fail('The server stopped accepting parts. Retry later with the same upload key.')
                time.sleep(min(30.0, window['wait'] if window['wait'] is not None else 1.0))
                current = detail(identifier)
                if current['status'] != 'receiving':
                    return current
                continue
            # Replies can be handled out of order, so the last one may describe an
            # older state. Only a fresh receipt proves that bytes are missing.
            stale = split and current['offset'] != size
            if not refresh and not stale:
                return current
            refreshes += 1
            if refreshes > _RESUMABLE_ATTEMPTS:
                raise fail('The upload receipt kept changing. Retry using the same upload key and file.')
            current = detail(identifier)
            if current['status'] != 'receiving':
                return current

    def _finish_split_upload(self, current, *, size, endpoint, detail, fail, key):
        """Complete a split receipt and wait until the server stops storing parts.

        Returns ``{'status': 'completed', 'file_id': ..., ...}`` once the file is
        ready. Unlike one-message uploads there is no task: the receipt itself
        reports progress, so this polls ``GET`` on the receipt.
        """
        identifier = current['upload_id']
        url = f'{endpoint}{identifier}/'
        deadline = time.monotonic() + _SPLIT_STALL_SECONDS
        stored = -1
        while True:
            status = current['status']
            if status == 'completed':
                return {'status': 'completed', 'file_id': current['file_id'], 'upload_id': identifier,
                        'idempotency_key': key, 'sha256': current.get('sha256'), 'size_bytes': size}
            if status == 'failed':
                raise fail(f"The server could not store the file ({current.get('error_code') or 'failed'}). "
                           'Upload it again with a new upload key.')
            if status == 'expired':
                raise fail('The upload receipt expired. Check the original upload key.')
            if status == 'receiving':
                if current['offset'] != size:
                    raise fail('The upload stopped before every byte was sent. Retry with the same upload key.')
                try:
                    with self._session.post(f'{url}complete/', timeout=self.timeout) as response:
                        if response.status_code not in (202, 409) and response.status_code < 500:
                            self._raise_for_response(response, UploadError)
                except requests.RequestException:
                    pass
            else:
                parts = current.get('parts_stored')
                if parts != stored:
                    stored = parts
                    deadline = time.monotonic() + _SPLIT_STALL_SECONDS
                elif time.monotonic() >= deadline:
                    raise fail('The server has not stored a part for a long time. '
                               'Check the upload later with the same upload key.')
                if current.get('parts_failed'):
                    raise fail('The server could not store part of the file after several attempts. '
                               'Ask the administrator to retry it, then check again with the same upload key.')
                time.sleep(self.poll_interval)
            current = detail(identifier)

    def upload_resumable_async(
        self, source: Union[str, Path, bytes, IO[bytes]], filename: Optional[str] = None, *,
        idempotency_key: Optional[str] = None, chunk_size: Optional[int] = None,
        parallel: bool = True, max_parallel_chunks: Optional[int] = None,
        progress: Optional[Callable[[int, int], None]] = None, split: bool = False,
    ) -> Dict[str, Any]:
        """Stage a file in bounded requests and return its durable job.

        ``parallel`` (default on) sends chunks concurrently when the server
        supports it, adapting the number in flight (at most 6, or
        ``max_parallel_chunks``) and the chunk size to the connection. Set
        ``parallel=False`` or ``max_parallel_chunks=1`` to force one chunk at a
        time. ``chunk_size`` (at most 8 MiB) fixes the largest chunk; leave it
        unset to let the client size chunks. ``progress(sent, total)`` is
        called as bytes are acknowledged.

        ``split=True`` asks a server with split uploads enabled to store the
        file in parts, which allows files larger than 2 GiB (up to the
        server's ``UPLOAD_MAX_FILE_BYTES``). Chunks then go lowest offset first
        and never beyond the server's part window, and this call returns
        ``{'status': 'completed', 'file_id': ...}`` once every part is stored:
        a split upload has no task to poll. Servers without split uploads keep
        files up to 2 GiB in one message as before.
        """
        payload, _, _, _ = self._post_resumable_upload(
            source, filename, idempotency_key, chunk_size, parallel=parallel,
            max_parallel_chunks=max_parallel_chunks, progress=progress, split=split)
        return cast(Dict[str, Any], payload)

    def upload_resumable(
        self, source: Union[str, Path, bytes, IO[bytes]], filename: Optional[str] = None, *,
        idempotency_key: Optional[str] = None, chunk_size: Optional[int] = None,
        parallel: bool = True, max_parallel_chunks: Optional[int] = None,
        progress: Optional[Callable[[int, int], None]] = None, split: bool = False,
    ) -> UploadedFile:
        """Resume the same file using the same UUID and wait for storage completion.

        Accepts the same transfer options as :meth:`upload_resumable_async`,
        including ``split=True`` for files larger than 2 GiB.
        """
        payload, size, name, mime = self._post_resumable_upload(
            source, filename, idempotency_key, chunk_size, parallel=parallel,
            max_parallel_chunks=max_parallel_chunks, progress=progress, split=split)
        if payload.get('status') == 'completed' and payload.get('file_id'):
            # A file stored in parts: it is already ready (see _finish_split_upload).
            file_id = payload['file_id']
            return UploadedFile(file_id=file_id, view_url=f'{self.base_url}/files/view/{file_id}/',
                                download_url=f'{self.base_url}/files/download/{file_id}/',
                                original_filename=name, size_bytes=size, mime_type=mime)
        try:
            return self._wait_for_upload(payload['task_id'], name, size, mime)
        except TeleStoreError as exc:
            exc.idempotency_key = payload['idempotency_key']
            raise

    def get_upload_status(self, task_id: str) -> Dict[str, Any]:
        """Return current status for a pending upload task."""
        return self._get_upload_status(f"{self.base_url}/files/upload/status/{task_id}/")

    def get_upload_request_status(self, idempotency_key: str) -> Dict[str, Any]:
        """Find an accepted upload by its request key without resending bytes."""
        try:
            key = UUID(idempotency_key)
        except (ValueError, TypeError, AttributeError) as exc:
            raise UploadError('The upload key must be a UUID string.') from exc
        return self._get_upload_status(f'{self.base_url}/files/upload/requests/{key}/')

    def _get_upload_status(self, url: str) -> Dict[str, Any]:
        try:
            response = self._session.get(url, timeout=self.timeout)
        except requests.RequestException as exc:
            raise UploadError(f"Upload status request failed: {exc}") from exc

        try:
            self._raise_for_response(response, UploadError)
            try:
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError('Expected a status object')
                return payload
            except ValueError as exc:
                raise UploadError('Upload status response was invalid.') from exc
        finally:
            response.close()

    def retry_upload(self, upload_id: int) -> Dict[str, Any]:
        """Retry a failed staged job without resending bytes; active jobs return 409."""
        try:
            response = self._session.post(
                f'{self.base_url}/files/upload/retry/{upload_id}/', timeout=self.timeout)
        except requests.RequestException as exc:
            raise UploadError('Unable to request upload retry.', upload_id=upload_id) from exc
        try:
            self._raise_for_response(response, UploadError)
            return cast(Dict[str, Any], response.json())
        finally:
            response.close()

    def wait_for_upload(self, task_id: str) -> UploadedFile:
        """Resume waiting for a known task without uploading the file again."""
        return self._wait_for_upload(task_id, 'upload', 0, 'application/octet-stream')

    def close(self) -> None:
        self._session.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()

    def download(
        self,
        file_id: str,
        destination: Optional[Union[str, Path]] = None,
        *,
        resume: bool = False,
    ) -> Union[bytes, Path]:
        """
        Download a file from TeleStore.

        Pass a destination to stream with bounded memory. Returning bytes
        requires enough memory for the full file.

        Parameters
        ----------
        file_id:
            The opaque file identifier returned by :meth:`upload`.
        destination:
            Optional filesystem path.  When provided the downloaded bytes are
            written to this location and the resolved :class:`~pathlib.Path`
            is returned.  When omitted the raw ``bytes`` are returned.
        resume:
            Continue from an identity-scoped partial when a content digest is available. This requires
            a destination path and retains partial bytes after interruption.

        Returns
        -------
        bytes or Path
            Raw bytes when *destination* is ``None``; the destination
            :class:`~pathlib.Path` otherwise.

        Raises
        ------
        :exc:`~telestore.exceptions.DownloadError`
            If the server returns a non-200 response or the connection fails.
        """
        url = f"{self.base_url}/files/download/{file_id}/"
        if resume and destination is None:
            raise ValueError("resume=True requires a destination path")

        dest_path = Path(destination) if destination is not None else None
        partial_path = None
        offset = 0
        headers = None
        if dest_path is not None and resume:
            partial_path = _partial_path(dest_path, url)
            if partial_path.exists():
                offset = partial_path.stat().st_size
                if offset:
                    headers = {"Range": f"bytes={offset}-"}

        try:
            request_kwargs = {"stream": True, "timeout": self.timeout}
            if headers:
                request_kwargs["headers"] = headers
            response = self._session.get(url, **request_kwargs)
        except requests.RequestException as exc:
            raise DownloadError(f"Download request failed: {exc}") from exc

        staged_path = None
        try:
            if offset and response.status_code in (206, 416) and not _content_digest(response):
                # Older servers do not expose a verifiable representation.
                response.close()
                response = self._session.get(url, stream=True, timeout=self.timeout)
                offset = 0
            if (
                offset
                and response.status_code == 416
                and response.headers.get("Content-Range") == f"bytes */{offset}"
                and partial_path is not None
                and dest_path is not None
            ):
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    _verify_download(partial_path, _content_digest(response))
                except DownloadError:
                    partial_path.unlink()
                    raise
                os.replace(partial_path, dest_path)
                return dest_path
            self._raise_for_response(response, DownloadError)
            if response.status_code != 200 and not (offset and response.status_code == 206):
                raise DownloadError("Unexpected download response.")
            if dest_path is not None:
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                append = False
                expected_total = None
                if offset and response.status_code == 206:
                    content_range = response.headers.get("Content-Range", "")
                    prefix = f"bytes {offset}-"
                    if not content_range.startswith(prefix) or "/" not in content_range:
                        raise DownloadError("Server returned an invalid resume range.")
                    try:
                        expected_total = int(content_range.rsplit("/", 1)[1])
                    except ValueError as exc:
                        raise DownloadError("Server returned an invalid resume range.") from exc
                    append = True
                elif offset and response.status_code == 200:
                    offset = 0

                if resume:
                    staged_path = str(partial_path)
                    mode = "ab" if append else "wb"
                    fh_context = open(staged_path, mode)
                else:
                    fh_context = tempfile.NamedTemporaryFile(dir=dest_path.parent, delete=False)

                with fh_context as fh:
                    staged_path = fh.name
                    for chunk in response.iter_content(chunk_size=_DOWNLOAD_CHUNK_SIZE):
                        if chunk:
                            fh.write(chunk)
                actual_size = os.path.getsize(staged_path)
                if expected_total is None:
                    content_length = response.headers.get("Content-Length")
                    if content_length and content_length.isdigit():
                        expected_total = offset + int(content_length)
                if expected_total is not None and actual_size != expected_total:
                    raise DownloadError(
                        f"Download ended at {actual_size} bytes; expected {expected_total}."
                    )
                digest = _content_digest(response)
                if digest:
                    try:
                        _verify_download(staged_path, digest)
                    except DownloadError:
                        if resume:
                            os.unlink(staged_path)
                        raise
                os.replace(staged_path, dest_path)
                staged_path = None
                return dest_path
            with BytesIO() as buffer:
                for chunk in response.iter_content(chunk_size=_DOWNLOAD_CHUNK_SIZE):
                    buffer.write(chunk)
                return buffer.getvalue()
        except (requests.RequestException, OSError) as exc:
            raise DownloadError('Download interrupted; destination was not replaced.') from exc
        finally:
            response.close()
            if staged_path is not None and not resume:
                os.unlink(staged_path)

    def get_url(self, file_id: str, mode: str = "view") -> str:
        """
        Return the direct URL for a TeleStore file **without** making a
        network request.

        Private files require an owning session or ``x-api-key`` request to
        use this URL.  Use :meth:`share` when you need an anonymous public URL.

        Parameters
        ----------
        file_id:
            The opaque file identifier returned by :meth:`upload`.
        mode:
            Either ``"view"`` (inline) or ``"download"`` (attachment).

        Returns
        -------
        str
            The fully qualified URL.

        Raises
        ------
        ValueError
            If *mode* is not ``"view"`` or ``"download"``.
        """
        if mode == "view":
            return f"{self.base_url}/files/view/{file_id}/"
        if mode == "download":
            return f"{self.base_url}/files/download/{file_id}/"
        raise ValueError(
            f"Invalid mode {mode!r}. Expected 'view' or 'download'."
        )

    def share(
        self,
        file_id: str,
        expires_in_seconds: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Enable public sharing for a file and return share metadata.

        When ``expires_in_seconds`` is provided, TeleStore returns signed
        expiring view/download URLs.  When omitted, the direct public URLs stay
        available until sharing is revoked.
        """
        url = f"{self.base_url}/files/share/{file_id}/"
        payload: Dict[str, Any] = {"is_public": True}
        if expires_in_seconds is not None:
            payload["expires_in_seconds"] = expires_in_seconds

        try:
            response = self._session.post(url, json=payload, timeout=self.timeout)
        except requests.RequestException as exc:
            raise UploadError(f"Share request failed: {exc}") from exc

        self._raise_for_response(response, UploadError)
        return cast(Dict[str, Any], response.json())

    def make_private(self, file_id: str) -> Dict[str, Any]:
        """Disable public sharing for a file."""
        url = f"{self.base_url}/files/share/{file_id}/"

        try:
            response = self._session.post(url, json={"is_public": False}, timeout=self.timeout)
        except requests.RequestException as exc:
            raise UploadError(f"Share update request failed: {exc}") from exc

        self._raise_for_response(response, UploadError)
        return cast(Dict[str, Any], response.json())

    def _recovery_request(self, method, path, **kwargs):
        try:
            response = self._session.request(method, f'{self.base_url}{path}', timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            raise UploadError('Recovery request failed; inspect file status before retrying.') from exc
        try:
            self._raise_for_response(response, UploadError)
            return response.json()
        finally:
            response.close()

    def list_trash(self, after=None) -> Dict[str, Any]:
        """Return a page of deleted files and next_cursor; no raw backup access."""
        return self._recovery_request('GET', '/files/trash/', params={'after': after} if after is not None else None)

    def restore(self, file_id: str) -> Dict[str, Any]:
        """Restore privately within the recovery window; staff required after expiry."""
        return self._recovery_request('POST', f'/files/restore/{file_id}/')

    def list_replicas(self, file_id: str) -> Dict[str, Any]:
        """List owner-visible replica status without Telegram credentials or invite links."""
        return self._recovery_request('GET', f'/files/replicas/{file_id}/')

    def permanently_delete(self, file_id: str) -> Dict[str, Any]:
        """Erase an expired owned file when retention permits; audit records remain."""
        return self._recovery_request('DELETE', f'/files/purge/{file_id}/')

    def delete_replica(self, file_id: str, replica_id: int) -> Dict[str, Any]:
        """Suppress an extra replica; server protects a verified surviving copy."""
        return self._recovery_request('DELETE', f'/files/replicas/{file_id}/{replica_id}/')

    def delete(self, file_id: str) -> None:
        """Delete a file by ``file_id`` using the API-key protected endpoint.

        Raises
        ------
        AuthenticationError
            If the API key is invalid (HTTP 401).
        FileNotFoundError
            If the file does not exist (HTTP 404).
        UploadError
            For other client errors (4xx).
        ServerError
            For server-side failures (5xx).
        """
        url = f"{self.base_url}/files/delete/{file_id}/"

        try:
            response = self._session.delete(url, timeout=self.timeout)
        except requests.RequestException as exc:
            from .exceptions import UploadError
            raise UploadError(f"Delete request failed: {exc}") from exc

        from .exceptions import UploadError as _UploadError
        self._raise_for_response(response, _UploadError)
        # No payload expected on success.

    def list_files(self, ids_only: bool = False) -> Union[List[Dict[str, Any]], List[str]]:
        """Return metadata for every file owned by the authenticated user.

        Parameters
        ----------
        ids_only:
            When ``True`` only the ``file_id`` values are returned.  Defaults
            to ``False`` which yields the raw JSON dictionaries provided by
            the TeleStore API (including filename, size, URLs, etc.).

        Returns
        -------
        list
            Either a list of dictionaries (full metadata) or a list of
            ``file_id`` strings when *ids_only* is ``True``.

        Raises
        ------
        AuthenticationError
            If the API key is invalid (HTTP 401).
        UploadError
            For other client errors (4xx).
        ServerError
            For server-side failures (5xx).
        """
        if ids_only:
            return [item["file_id"] for item in self.iter_files()]
        return list(self.iter_files())

    def iter_files(self, page_size: int = 100) -> Iterator[Dict[str, Any]]:
        """Iterate files a page at a time. Older servers return one complete page."""
        if not 1 <= page_size <= 100:
            raise ValueError("page_size must be between 1 and 100")
        params = {"limit": page_size}
        while True:
            try:
                response = self._session.get(f"{self.base_url}/files/list/", params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                raise UploadError("File listing failed.") from exc
            try:
                self._raise_for_response(response, UploadError)
                payload = response.json()
            finally:
                response.close()
            yield from payload["files"]
            cursor = payload.get("next_cursor")
            if cursor is None:
                break
            if not cursor or cursor == params.get("cursor"):
                raise UploadError("Invalid file listing cursor.")
            params = {"limit": page_size, "cursor": cursor}

    def list_file_ids(self) -> List[str]:
        """Convenience wrapper that returns only ``file_id`` strings.

        Equivalent to calling :meth:`list_files` with ``ids_only=True``
        but with a narrower return type for easier consumption.
        """

        return cast(List[str], self.list_files(ids_only=True))

    def url_upload(
        self,
        url: str,
        filename: Optional[str] = None,
    ) -> UploadedFile:
        """
        Download content from an arbitrary URL and upload it to TeleStore.

        Useful for mirroring publicly accessible files without saving them to
        disk first.

        Parameters
        ----------
        url:
            The URL to fetch.
        filename:
            Override the filename used when uploading to TeleStore.  When
            omitted the last path segment of *url* is used, falling back to
            ``"upload"``.

        Returns
        -------
        UploadedFile
            Metadata for the uploaded file.

        Raises
        ------
        :exc:`~telestore.exceptions.UploadError`
            If the remote URL cannot be fetched or the upload fails.
        """
        if filename is None:
            filename = url.split('?')[0].rstrip('/').split('/')[-1] or 'upload'
        try:
            with requests.get(url, timeout=self.timeout, stream=True) as remote:
                remote.raise_for_status()
                with tempfile.TemporaryFile() as staged:
                    total = 0
                    for chunk in remote.iter_content(chunk_size=_DOWNLOAD_CHUNK_SIZE):
                        total += len(chunk)
                        if total > _MAX_FILE_SIZE:
                            raise FileSizeError('Remote content exceeds 2 GiB.')
                        staged.write(chunk)
                    staged.seek(0)
                    return self.upload(staged, filename=filename)
        except requests.RequestException as exc:
            raise UploadError('Failed to fetch remote content.') from exc

    # ------------------------------------------------------------------
    # Convenience wrappers
    # ------------------------------------------------------------------

    def upload_image(
        self,
        source: Union[str, Path, bytes, IO[bytes]],
        filename: Optional[str] = None,
    ) -> UploadedFile:
        """
        Upload an image file and validate its MIME type.

        Behaves identically to :meth:`upload` but raises
        :exc:`~telestore.exceptions.UploadError` if the detected MIME type
        does not begin with ``"image/"``.

        Parameters
        ----------
        source:
            The image content (path, bytes, or file-like object).
        filename:
            Optional filename override.

        Returns
        -------
        UploadedFile

        Raises
        ------
        :exc:`~telestore.exceptions.UploadError`
            If the content is not detected as an image.
        """
        payload, size, name, mime = self._post_upload(source, filename, require_image=True)
        if payload.get('status') == 'pending' and payload.get('task_id'):
            return self._wait_for_upload(payload['task_id'], name, size, mime)
        return self._build_uploaded_file(payload, name, size, mime)

    def upload_text(
        self,
        text: str,
        filename: str = "file.txt",
        encoding: str = "utf-8",
    ) -> UploadedFile:
        """
        Encode a string and upload it as a plain-text file.

        Parameters
        ----------
        text:
            The string content to upload.
        filename:
            Filename to use on TeleStore.  Defaults to ``"file.txt"``.
        encoding:
            Character encoding used to convert the string to bytes.
            Defaults to ``"utf-8"``.

        Returns
        -------
        UploadedFile
        """
        content = text.encode(encoding)
        return self.upload(content, filename=filename)

    def upload_json(
        self,
        data: Dict,
        filename: str = "data.json",
    ) -> UploadedFile:
        """
        Serialise a dictionary to JSON and upload it to TeleStore.

        Parameters
        ----------
        data:
            A JSON-serialisable dictionary.
        filename:
            Filename to use on TeleStore.  Defaults to ``"data.json"``.

        Returns
        -------
        UploadedFile
        """
        content = _json.dumps(data, ensure_ascii=False).encode("utf-8")
        return self.upload(content, filename=filename)

    def download_text(
        self,
        file_id: str,
        encoding: str = "utf-8",
    ) -> str:
        """
        Download a file and decode its contents as a string.

        Parameters
        ----------
        file_id:
            The opaque file identifier returned by :meth:`upload`.
        encoding:
            Character encoding to use when decoding.  Defaults to ``"utf-8"``.

        Returns
        -------
        str
        """
        raw: bytes = self.download(file_id)  # type: ignore[assignment]
        return raw.decode(encoding)

    def download_json(self, file_id: str) -> Dict:
        """
        Download a file and parse its contents as JSON.

        Parameters
        ----------
        file_id:
            The opaque file identifier returned by :meth:`upload`.

        Returns
        -------
        dict
        """
        raw: bytes = self.download(file_id)  # type: ignore[assignment]
        return _json.loads(raw)
