from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from botocore.exceptions import ClientError, EndpointConnectionError

from django.test import SimpleTestCase
from django.test import override_settings

from core.staging import (
    FilesystemStagingBackend,
    S3StagingBackend,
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
