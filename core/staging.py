"""Durable staging backends for uploads.

Both backends accept chunks without loading the complete upload into memory.
Filesystem keys resolve below the configured root. The S3 backend uses the
configured bucket and key prefix.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Iterable, Iterator, Optional, Union
from uuid import UUID, uuid4
import errno
import os
import shutil
import tempfile
import time

from django.conf import settings


DEFAULT_CHUNK_SIZE = 1024 * 1024
SINGLE_MESSAGE_MAX_BYTES = 2 * 1024 ** 3


def upload_file_limit() -> int:
    """Return the largest file that can fit into an idle transfer slot.

    This is the single-message limit: never above 2 GiB, even when split
    uploads (Stage 2, files/parts/config.max_file_bytes) allow larger files.
    """
    limit = min(settings.UPLOAD_MAX_FILE_BYTES, SINGLE_MESSAGE_MAX_BYTES, settings.UPLOAD_USER_ACTIVE_BYTES,
                settings.UPLOAD_GLOBAL_ACTIVE_BYTES, settings.UPLOAD_STAGING_MAX_BYTES)
    if settings.UPLOAD_STAGING_BACKEND == 's3':
        limit = min(limit, settings.UPLOAD_SCRATCH_MAX_BYTES)
    return limit


class StagingError(Exception):
    """Base error for staging operations."""


class StagingConfigurationError(StagingError):
    """The staging backend is missing required configuration."""


class StagingNotFoundError(StagingError):
    """A referenced staged object does not exist."""


class StagingUnavailableError(StagingError):
    """A temporary failure prevented reading retained bytes from staging."""


class StagingCapacityError(StagingUnavailableError):
    """A local staging or scratch volume cannot safely accept more bytes."""


class StagingIntegrityError(StagingError):
    """Staged content does not match its expected size or checksum."""


class StagingWriteError(StagingError):
    """Writing staged content failed before it became ready."""


class UnsupportedStagingBackendError(StagingError):
    """The requested staging backend is declared but not implemented."""


def ensure_disk_capacity(directory: Union[str, os.PathLike[str]], required_bytes: int) -> None:
    if shutil.disk_usage(directory).free - required_bytes < settings.UPLOAD_DISK_MIN_FREE_BYTES:
        raise StagingCapacityError('Temporary upload storage is full.')


def raise_if_disk_full(error: Exception) -> None:
    if isinstance(error, OSError) and error.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC)):
        raise StagingCapacityError('Temporary upload storage is full.') from error


@dataclass(frozen=True)
class StagedObject:
    """A ready-to-read staged object and the integrity data recorded at write."""

    key: str
    path: Path
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class StagedObjectStat:
    """Filesystem metadata for a staged object."""

    key: str
    path: Path
    size_bytes: int
    modified_at_ns: int


StagedReference = Union[str, StagedObject]


class StagingBackend(ABC):
    """Interface implemented by durable staging backends."""

    @abstractmethod
    def write(self, chunks: Iterable[bytes]) -> StagedObject:
        """Persist chunks and return a ready staged object."""

    @abstractmethod
    def stat(self, staged: StagedReference) -> StagedObjectStat:
        """Return metadata for a ready staged object."""

    @abstractmethod
    def read(self, staged: StagedReference, chunk_size: int = DEFAULT_CHUNK_SIZE) -> Iterator[bytes]:
        """Read a ready staged object in bounded chunks."""

    @abstractmethod
    def verify(
        self,
        staged: StagedReference,
        *,
        expected_size: Optional[int] = None,
        expected_sha256: Optional[str] = None,
    ) -> StagedObjectStat:
        """Verify staged content, raising StagingIntegrityError on mismatch."""

    @abstractmethod
    def delete(self, staged: StagedReference) -> None:
        """Permanently remove a ready staged object."""

    def settle(self, staged: StagedReference) -> None:
        """Note that a database row now references this object."""

    def abandoned(self, older_than_seconds: float) -> list[str]:
        """Keys written but never settled or deleted, oldest writes first."""
        return []

    def discard(self, key: str) -> None:
        """Remove everything an abandoned write left behind."""


class FilesystemStagingBackend(StagingBackend):
    """Stage upload bytes on a local or shared filesystem volume."""

    def __init__(self, root: Optional[Union[str, os.PathLike[str]]] = None):
        configured_root = root if root is not None else getattr(settings, 'UPLOAD_STAGING_DIR', None)
        if not configured_root:
            raise StagingConfigurationError('UPLOAD_STAGING_DIR must be configured for filesystem staging')
        self.root = Path(configured_root).expanduser().resolve()

    def write(self, chunks: Iterable[bytes]) -> StagedObject:
        self._ensure_root()
        identifier = uuid4().hex
        key = f'{identifier}.ready'
        ready_path = self._path_for_key(key)
        partial_path = self._path_for_partial(identifier)
        marker_path = self._path_for_marker(key)
        digest = sha256()
        size_bytes = 0

        try:
            # The marker says "no job references this yet". It outlives a crash,
            # which is what lets cleanup recognise the copy as abandoned.
            marker_path.touch(exist_ok=False)
            with partial_path.open('xb') as target:
                for chunk in chunks:
                    data = self._coerce_chunk(chunk)
                    if not data:
                        continue
                    ensure_disk_capacity(self.root, len(data))
                    target.write(data)
                    digest.update(data)
                    size_bytes += len(data)
                target.flush()
                os.fsync(target.fileno())
            os.replace(partial_path, ready_path)
        except Exception as exc:
            self._remove_if_exists(partial_path)
            self._remove_if_exists(ready_path)
            self._remove_if_exists(marker_path)
            if isinstance(exc, StagingError):
                raise
            raise_if_disk_full(exc)
            raise StagingWriteError('Unable to write staged upload content') from exc

        return StagedObject(
            key=key,
            path=ready_path,
            size_bytes=size_bytes,
            sha256=digest.hexdigest(),
        )

    def stat(self, staged: StagedReference) -> StagedObjectStat:
        key = self._key_from_reference(staged)
        path = self._path_for_key(key)
        try:
            file_stat = path.stat()
        except FileNotFoundError as exc:
            raise StagingNotFoundError(f'Staged object {key!r} was not found') from exc
        if not path.is_file():
            raise StagingNotFoundError(f'Staged object {key!r} was not found')
        return StagedObjectStat(
            key=key,
            path=path,
            size_bytes=file_stat.st_size,
            modified_at_ns=file_stat.st_mtime_ns,
        )

    def read(self, staged: StagedReference, chunk_size: int = DEFAULT_CHUNK_SIZE) -> Iterator[bytes]:
        if chunk_size <= 0:
            raise StagingConfigurationError('chunk_size must be positive')
        path = self.stat(staged).path
        try:
            with path.open('rb') as source:
                while chunk := source.read(chunk_size):
                    yield chunk
        except FileNotFoundError as exc:
            raise StagingNotFoundError(f'Staged object {self._key_from_reference(staged)!r} was not found') from exc

    def verify(
        self,
        staged: StagedReference,
        *,
        expected_size: Optional[int] = None,
        expected_sha256: Optional[str] = None,
    ) -> StagedObjectStat:
        if isinstance(staged, StagedObject):
            expected_size = staged.size_bytes if expected_size is None else expected_size
            expected_sha256 = staged.sha256 if expected_sha256 is None else expected_sha256
        if expected_size is None or expected_sha256 is None:
            raise StagingConfigurationError('expected_size and expected_sha256 are required to verify a staging key')
        if expected_size < 0:
            raise StagingConfigurationError('expected_size cannot be negative')

        current = self.stat(staged)
        digest = sha256()
        actual_size = 0
        for chunk in self.read(staged):
            digest.update(chunk)
            actual_size += len(chunk)
        if actual_size != expected_size or digest.hexdigest().lower() != expected_sha256.lower():
            raise StagingIntegrityError(f'Staged object {current.key!r} failed integrity verification')
        return current

    def delete(self, staged: StagedReference) -> None:
        key = self._key_from_reference(staged)
        path = self._path_for_key(key)
        try:
            path.unlink()
        except FileNotFoundError as exc:
            raise StagingNotFoundError(f'Staged object {key!r} was not found') from exc
        finally:
            self.settle(key)

    def settle(self, staged: StagedReference) -> None:
        try:
            self._remove_if_exists(self._path_for_marker(self._key_from_reference(staged)))
        except OSError:
            pass  # A leftover marker is harmless: cleanup sees the job and removes it.

    def abandoned(self, older_than_seconds: float) -> list[str]:
        cutoff = time.time() - older_than_seconds
        found = []
        for marker in self.root.glob('.*.writing'):
            key = f'{marker.name[1:-len(".writing")]}.ready'
            try:
                self._key_from_reference(key)
                paths = [marker, self._path_for_key(key), self._path_for_partial(key.split('.', 1)[0])]
                newest = max(path.stat().st_mtime for path in paths if path.exists())
            except (OSError, ValueError, StagingConfigurationError):
                continue
            if newest < cutoff:
                found.append((newest, key))
        return [key for _newest, key in sorted(found)]

    def discard(self, key: str) -> None:
        key = self._key_from_reference(key)
        if not self._path_for_marker(key).exists():
            return
        self._remove_if_exists(self._path_for_partial(key.split('.', 1)[0]))
        self._remove_if_exists(self._path_for_key(key))
        self.settle(key)

    def _ensure_root(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise_if_disk_full(exc)
            raise StagingConfigurationError(f'Unable to create staging root {self.root}') from exc
        if not self.root.is_dir():
            raise StagingConfigurationError(f'Staging root {self.root} is not a directory')

    def _key_from_reference(self, staged: StagedReference) -> str:
        key = staged.key if isinstance(staged, StagedObject) else staged
        if not isinstance(key, str):
            raise StagingConfigurationError('Staging key must be a string')
        try:
            identifier, suffix = key.split('.', 1)
            UUID(hex=identifier)
        except (AttributeError, ValueError) as exc:
            raise StagingConfigurationError('Invalid staging key') from exc
        if suffix != 'ready' or key != f'{identifier}.ready':
            raise StagingConfigurationError('Invalid staging key')
        return key

    def _path_for_key(self, key: str) -> Path:
        self._key_from_reference(key)
        path = (self.root / key).resolve()
        if path.parent != self.root:
            raise StagingConfigurationError('Staging key resolves outside the configured root')
        return path

    def _path_for_partial(self, identifier: str) -> Path:
        return self.root / f'.{identifier}.partial'

    def _path_for_marker(self, key: str) -> Path:
        return self.root / f'.{key.split(".", 1)[0]}.writing'

    @staticmethod
    def _coerce_chunk(chunk: bytes) -> bytes:
        if isinstance(chunk, bytes):
            return chunk
        if isinstance(chunk, bytearray):
            return bytes(chunk)
        if isinstance(chunk, memoryview):
            return chunk.tobytes()
        raise StagingWriteError('Staging chunks must be bytes-like objects')

    @staticmethod
    def _remove_if_exists(path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


class S3StagingBackend(StagingBackend):
    """S3-compatible staging using bounded local spooling for an atomic upload."""

    def __init__(self, *, bucket: str, prefix: str = '', client=None):
        if not bucket:
            raise StagingConfigurationError('An S3 staging bucket must be configured')
        self.bucket = bucket
        self.prefix = prefix.strip('/')
        self.client = client

    def write(self, chunks: Iterable[bytes]) -> StagedObject:
        digest = sha256()
        size_bytes = 0
        key = '/'.join(part for part in (self.prefix, f'{uuid4().hex}.ready') if part)
        spool_memory_limit = DEFAULT_CHUNK_SIZE * 4
        try:
            spool_directory = tempfile.gettempdir()
            with tempfile.SpooledTemporaryFile(max_size=spool_memory_limit, mode='w+b', dir=spool_directory) as spool:
                for chunk in chunks:
                    data = FilesystemStagingBackend._coerce_chunk(chunk)
                    if size_bytes + len(data) > spool_memory_limit:
                        required = len(data) if size_bytes > spool_memory_limit else size_bytes + len(data)
                        ensure_disk_capacity(spool_directory, required)
                    spool.write(data)
                    digest.update(data)
                    size_bytes += len(data)
                spool.seek(0)
                self._client().put_object(
                    Bucket=self.bucket, Key=key, Body=spool,
                    Metadata={'sha256': digest.hexdigest(), 'size-bytes': str(size_bytes)},
                )
        except Exception as exc:
            if isinstance(exc, StagingError):
                raise
            raise_if_disk_full(exc)
            raise StagingWriteError('Unable to write staged S3 upload content') from exc
        return StagedObject(key=key, path=Path(key), size_bytes=size_bytes, sha256=digest.hexdigest())

    def stat(self, staged: StagedReference) -> StagedObjectStat:
        from botocore.exceptions import ClientError

        key = staged.key if isinstance(staged, StagedObject) else staged
        try:
            response = self._client().head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') in {'404', 'NotFound', 'NoSuchKey'}:
                raise StagingNotFoundError('Staged S3 object was not found') from exc
            raise StagingError('Unable to inspect staged S3 content') from exc
        except Exception as exc:
            raise StagingError('Unable to inspect staged S3 content') from exc
        return StagedObjectStat(key=key, path=Path(key), size_bytes=response['ContentLength'], modified_at_ns=0)

    def read(self, staged: StagedReference, chunk_size: int = DEFAULT_CHUNK_SIZE) -> Iterator[bytes]:
        from botocore.exceptions import BotoCoreError, ClientError, ConnectionError, HTTPClientError, IncompleteReadError, SSLError

        if chunk_size <= 0:
            raise StagingConfigurationError('chunk_size must be positive')
        key = staged.key if isinstance(staged, StagedObject) else staged
        try:
            body = self._client().get_object(Bucket=self.bucket, Key=key)['Body']
            try:
                while chunk := body.read(chunk_size):
                    yield chunk
            finally:
                body.close()
        except ClientError as exc:
            error = exc.response.get('Error', {}).get('Code')
            status = exc.response.get('ResponseMetadata', {}).get('HTTPStatusCode', 0)
            if error in {'404', 'NotFound', 'NoSuchKey'}:
                raise StagingNotFoundError('Staged S3 object was not found') from None
            if status >= 500 or status == 429 or error in {'SlowDown', 'RequestTimeout', 'Throttling'}:
                raise StagingUnavailableError('The S3 staging service is temporarily unavailable') from None
            raise StagingError('Unable to read staged S3 content') from None
        except SSLError:
            raise StagingConfigurationError('Could not verify the S3 staging endpoint TLS certificate') from None
        except (ConnectionError, HTTPClientError, IncompleteReadError):
            raise StagingUnavailableError('The S3 staging service is temporarily unavailable') from None
        except BotoCoreError:
            raise StagingError('Unable to read staged S3 content') from None

    def verify(self, staged: StagedReference, *, expected_size: Optional[int] = None, expected_sha256: Optional[str] = None) -> StagedObjectStat:
        if isinstance(staged, StagedObject):
            expected_size = staged.size_bytes if expected_size is None else expected_size
            expected_sha256 = staged.sha256 if expected_sha256 is None else expected_sha256
        if expected_size is None or expected_sha256 is None:
            raise StagingConfigurationError('expected_size and expected_sha256 are required')
        current = self.stat(staged)
        digest = sha256()
        actual_size = 0
        for chunk in self.read(staged):
            digest.update(chunk)
            actual_size += len(chunk)
        if actual_size != expected_size or digest.hexdigest().lower() != expected_sha256.lower():
            raise StagingIntegrityError('Staged S3 object failed integrity verification')
        return current

    def delete(self, staged: StagedReference) -> None:
        key = staged.key if isinstance(staged, StagedObject) else staged
        try:
            self._client().delete_object(Bucket=self.bucket, Key=key)
        except Exception as exc:
            raise StagingError(f'Unable to delete staged S3 object {key!r}') from exc

    def _client(self):
        if self.client is not None:
            return self.client
        try:
            import boto3
        except ImportError as exc:
            raise UnsupportedStagingBackendError('boto3 is required for S3 staging') from exc
        return boto3.client(
            's3', endpoint_url=getattr(settings, 'UPLOAD_STAGING_S3_ENDPOINT', '') or None,
            region_name=getattr(settings, 'UPLOAD_STAGING_S3_REGION', '') or None,
            aws_access_key_id=getattr(settings, 'UPLOAD_STAGING_S3_ACCESS_KEY_ID', '') or None,
            aws_secret_access_key=getattr(settings, 'UPLOAD_STAGING_S3_SECRET_ACCESS_KEY', '') or None,
        )


def get_staging_backend() -> StagingBackend:
    """Return the configured backend without silently falling back between domains."""
    backend_name = getattr(settings, 'UPLOAD_STAGING_BACKEND', 'filesystem')
    if backend_name == 'filesystem':
        return FilesystemStagingBackend()
    if backend_name == 's3':
        return S3StagingBackend(
            bucket=getattr(settings, 'UPLOAD_STAGING_S3_BUCKET', ''),
            prefix=getattr(settings, 'UPLOAD_STAGING_S3_PREFIX', ''),
        )
    raise StagingConfigurationError(f'Unsupported staging backend {backend_name!r}')


def verify_staging_location(source) -> None:
    if (source.backend_kind != settings.UPLOAD_STAGING_BACKEND
            or source.storage_domain != settings.UPLOAD_STAGING_DOMAIN):
        raise StagingConfigurationError('The configured staging location does not match the retained upload.')


def materialize_for_transfer(backend: StagingBackend, staged: StagedReference, *, suffix: str = '',
                             expected_size=None, expected_sha256=None) -> tuple[Path, bool]:
    """Return a path accepted by Telegram clients and whether the caller must delete it.

    Filesystem staging already is a readable path. Object storage is copied in bounded
    chunks into worker-local scratch; this copy is never the authoritative retry source.
    """
    if isinstance(backend, FilesystemStagingBackend):
        if expected_sha256 is not None:
            return backend.verify(staged, expected_size=expected_size, expected_sha256=expected_sha256).path, False
        return backend.stat(staged).path, False
    scratch_dir = Path(getattr(settings, 'UPLOAD_SCRATCH_DIR', None) or tempfile.gettempdir())
    try:
        scratch_dir.mkdir(parents=True, exist_ok=True)
        if expected_size is not None:
            ensure_disk_capacity(scratch_dir, expected_size)
        fd, raw_path = tempfile.mkstemp(suffix=suffix, dir=scratch_dir)
    except OSError as exc:
        raise_if_disk_full(exc)
        raise
    path = Path(raw_path)
    try:
        digest = sha256()
        written = 0
        maximum = getattr(settings, 'UPLOAD_SCRATCH_MAX_BYTES', 0)
        with os.fdopen(fd, 'wb') as target:
            for chunk in backend.read(staged):
                written += len(chunk)
                if maximum and written > maximum:
                    raise StagingWriteError('Worker scratch capacity would be exceeded')
                ensure_disk_capacity(scratch_dir, len(chunk))
                target.write(chunk)
                digest.update(chunk)
            if expected_size is not None and written != expected_size:
                raise StagingIntegrityError('Transfer scratch size differs from receipt')
            if expected_sha256 is not None and digest.hexdigest() != expected_sha256.lower():
                raise StagingIntegrityError('Transfer scratch checksum differs from receipt')
            target.flush()
            os.fsync(target.fileno())
    except Exception as exc:
        path.unlink(missing_ok=True)
        raise_if_disk_full(exc)
        raise
    return path, True
