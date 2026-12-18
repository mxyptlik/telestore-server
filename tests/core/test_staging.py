from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import errno

from botocore.exceptions import ClientError, EndpointConnectionError

from django.test import SimpleTestCase
from django.test import override_settings

from core.staging import (
    FilesystemStagingBackend,
    S3StagingBackend,
    StagingCapacityError,
    StagingConfigurationError,
    StagingIntegrityError,
    StagingError,
    StagingNotFoundError,
    StagingUnavailableError,
    StagingWriteError,
    UnsupportedStagingBackendError,
    materialize_for_transfer,
)


class FilesystemStagingBackendTests(SimpleTestCase):
    def setUp(self):
        self.temporary_directory = TemporaryDirectory()
        self.root = Path(self.temporary_directory.name) / 'staging'
        self.backend = FilesystemStagingBackend(self.root)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_write_reads_verifies_and_deletes_chunked_content(self):
        staged = self.backend.write([b'hello ', bytearray(b'world'), memoryview(b'!')])

        self.assertTrue(staged.path.is_file())
        self.assertEqual(staged.path.parent, self.root.resolve())
        self.assertEqual(staged.size_bytes, 12)
        self.assertEqual(staged.sha256, '7509e5bda0c762d2bac7f90d758b5b2263fa01ccbc542ab5e3df163be08e6ca9')
        self.assertEqual(b''.join(self.backend.read(staged, chunk_size=3)), b'hello world!')
        self.assertEqual(self.backend.stat(staged).size_bytes, 12)
        self.assertEqual(self.backend.verify(staged).key, staged.key)

        self.backend.delete(staged)
        with self.assertRaises(StagingNotFoundError):
            self.backend.stat(staged)

    def test_write_failure_does_not_leave_partial_or_ready_content(self):
        def broken_chunks():
            yield b'first chunk'
            raise RuntimeError('source disconnected')

        with self.assertRaises(StagingWriteError):
            self.backend.write(broken_chunks())

        self.assertTrue(self.root.is_dir())
        self.assertEqual(list(self.root.iterdir()), [])

    @override_settings(UPLOAD_DISK_MIN_FREE_BYTES=10)
    def test_write_preserves_disk_reserve_and_removes_partial_content(self):
        free_space = [SimpleNamespace(free=15), SimpleNamespace(free=13)]
        with patch('core.staging.shutil.disk_usage', side_effect=free_space):
            with self.assertRaises(StagingCapacityError):
                self.backend.write([b'hello', b'next'])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_disk_full_during_flush_is_recoverable_and_removes_partial_content(self):
        with patch('core.staging.os.fsync', side_effect=OSError(errno.ENOSPC, 'full')):
            with self.assertRaises(StagingCapacityError):
                self.backend.write([b'hello'])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_verify_detects_changed_staged_content(self):
        staged = self.backend.write([b'unchanged'])
        staged.path.write_bytes(b'changed!!')

        with self.assertRaises(StagingIntegrityError):
            self.backend.verify(staged)

    def test_rejects_invalid_keys_and_invalid_chunks(self):
        with self.assertRaises(StagingConfigurationError):
            self.backend.stat('../../outside.ready')
        with self.assertRaises(StagingWriteError):
            self.backend.write(['not bytes'])
        with self.assertRaises(StagingConfigurationError):
            list(self.backend.read('00000000000000000000000000000000.ready', chunk_size=0))

    def test_deleting_unknown_object_is_explicit(self):
        with self.assertRaises(StagingNotFoundError):
            self.backend.delete('00000000000000000000000000000000.ready')

    def test_filesystem_materialization_reuses_the_ready_path(self):
        staged = self.backend.write([b'ready'])
        path, cleanup_required = materialize_for_transfer(self.backend, staged)

        self.assertEqual(path, staged.path)
        self.assertFalse(cleanup_required)

    @override_settings(UPLOAD_SCRATCH_MAX_BYTES=3)
    def test_object_materialization_enforces_worker_scratch_limit(self):
        class ObjectBackend:
            def read(self, staged):
                yield b'too-large'

        with self.assertRaises(StagingWriteError):
            materialize_for_transfer(ObjectBackend(), 'object-key')


class S3StagingBackendTests(SimpleTestCase):
    @override_settings(UPLOAD_DISK_MIN_FREE_BYTES=10)
    def test_spool_checks_all_buffered_bytes_before_rolling_to_disk(self):
        client = Mock()
        backend = S3StagingBackend(bucket='private-staging', client=client)
        with patch('core.staging.shutil.disk_usage', return_value=SimpleNamespace(free=2 * 1024**2 + 10)):
            with self.assertRaises(StagingCapacityError):
                backend.write([b'x' * (4 * 1024**2), b'y'])
        client.put_object.assert_not_called()

    @override_settings(UPLOAD_DISK_MIN_FREE_BYTES=10)
    def test_spool_rechecks_disk_capacity_after_rolling(self):
        client = Mock()
        backend = S3StagingBackend(bucket='private-staging', client=client)
        free_space = [SimpleNamespace(free=5 * 1024**2 + 10), SimpleNamespace(free=13)]
        with patch('core.staging.shutil.disk_usage', side_effect=free_space):
            with self.assertRaises(StagingCapacityError):
                backend.write([b'x' * (5 * 1024**2), b'next'])
        client.put_object.assert_not_called()

    @override_settings(UPLOAD_DISK_MIN_FREE_BYTES=10)
    def test_scratch_enforces_disk_floor_during_transfer_and_cleans_partial(self):
        class ObjectBackend:
            def read(self, staged):
                yield b'hello'
                yield b'next'

        with TemporaryDirectory() as scratch, self.settings(UPLOAD_SCRATCH_DIR=scratch):
            free_space = [SimpleNamespace(free=15), SimpleNamespace(free=13)]
            with patch('core.staging.shutil.disk_usage', side_effect=free_space):
                with self.assertRaises(StagingCapacityError):
                    materialize_for_transfer(ObjectBackend(), 'object-key')
            self.assertEqual(list(Path(scratch).iterdir()), [])

    @override_settings(UPLOAD_DISK_MIN_FREE_BYTES=10)
    def test_scratch_rejects_known_size_before_reading_object_storage(self):
        backend = Mock()
        with TemporaryDirectory() as scratch, self.settings(UPLOAD_SCRATCH_DIR=scratch):
            with patch('core.staging.shutil.disk_usage', return_value=SimpleNamespace(free=13)):
                with self.assertRaises(StagingCapacityError):
                    materialize_for_transfer(backend, 'object-key', expected_size=4)
            self.assertEqual(list(Path(scratch).iterdir()), [])
        backend.read.assert_not_called()

    def test_reads_distinguish_outages_missing_keys_and_denied_access(self):
        client = Mock()
        backend = S3StagingBackend(bucket='private-staging', client=client)
        failures = (
            (EndpointConnectionError(endpoint_url='https://storage.example.test'), StagingUnavailableError),
            (ClientError({'Error': {'Code': 'SlowDown'}}, 'GetObject'), StagingUnavailableError),
            (ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject'), StagingNotFoundError),
            (ClientError({'Error': {'Code': 'AccessDenied'}}, 'GetObject'), StagingError),
        )
        for failure, error_type in failures:
            with self.subTest(error=error_type):
                client.get_object.side_effect = failure
                with self.assertRaises(error_type) as caught:
                    next(backend.read('key'))
                self.assertIs(type(caught.exception), error_type)

    def test_materialized_bytes_must_match_the_original_receipt(self):
        class ObjectBackend:
            def read(self, staged):
                yield b'changed'

        with TemporaryDirectory() as scratch, self.settings(UPLOAD_SCRATCH_DIR=scratch):
            with self.assertRaises(StagingIntegrityError):
                materialize_for_transfer(ObjectBackend(), 'key', expected_size=7, expected_sha256='0' * 64)
            self.assertEqual(list(Path(scratch).iterdir()), [])

    def test_s3_requires_a_bucket(self):
        with self.assertRaises(StagingConfigurationError):
            S3StagingBackend(bucket='')

    def test_s3_backend_writes_ready_object_with_integrity_metadata(self):
        class FakeClient:
            def __init__(self):
                self.objects = {}

            def put_object(self, *, Bucket, Key, Body, Metadata):
                self.objects[(Bucket, Key)] = (Body.read(), Metadata)

        client = FakeClient()
        backend = S3StagingBackend(bucket='private-staging', prefix='uploads', client=client)

        staged = backend.write([b'hello ', b'object store'])

        body, metadata = client.objects[('private-staging', staged.key)]
        self.assertEqual(body, b'hello object store')
        self.assertEqual(staged.key, 'uploads/' + staged.key.split('/')[-1])
        self.assertEqual(metadata['sha256'], staged.sha256)
        self.assertEqual(metadata['size-bytes'], str(staged.size_bytes))


def test_s3_staging_distinguishes_missing_content_from_access_failure():
    from unittest.mock import Mock
    from botocore.exceptions import ClientError
    from core.staging import S3StagingBackend, StagingError, StagingNotFoundError

    client = Mock()
    backend = S3StagingBackend(bucket='upload-tests', client=client)
    client.head_object.side_effect = ClientError({'Error': {'Code': '403'}}, 'HeadObject')
    try:
        backend.stat('upload')
    except StagingError as exc:
        assert not isinstance(exc, StagingNotFoundError)
    else:
        raise AssertionError('Access failure must raise a staging error')

    client.head_object.side_effect = ClientError({'Error': {'Code': '404'}}, 'HeadObject')
    try:
        backend.stat('upload')
    except StagingNotFoundError:
        pass
    else:
        raise AssertionError('Missing content must raise StagingNotFoundError')
