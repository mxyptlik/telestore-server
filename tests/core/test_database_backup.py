import os
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase
from contextlib import closing
import boto3
from botocore.config import Config
from botocore.stub import ANY, Stubber
from cryptography.exceptions import InvalidTag
from core.database_backup import (
    BackupDestinationConflict, decrypt_snapshot, digest, encrypt_snapshot, native_snapshot, upload_encrypted_archive,
)


class DatabaseBackupTests(TestCase):
    def test_native_sqlite_round_trip_recovers_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with closing(sqlite3.connect(root / 'source.db')) as db, db:
                db.execute('CREATE TABLE owners (id INTEGER PRIMARY KEY, name TEXT)')
                db.execute("INSERT INTO owners VALUES (7, 'owner')")
            kind = native_snapshot({'ENGINE': 'django.db.backends.sqlite3', 'NAME': root / 'source.db'}, root / 'snapshot')
            key = os.urandom(32)
            encrypt_snapshot(root / 'snapshot', root / 'archive', key, kind)
            metadata = decrypt_snapshot(root / 'archive', root / 'restored.db', key)
            self.assertEqual(metadata['engine'], 'sqlite3')
            with closing(sqlite3.connect(root / 'restored.db')) as restored:
                self.assertEqual(restored.execute('SELECT name FROM owners WHERE id=7').fetchone(), ('owner',))

    def test_tampering_never_publishes_plaintext(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'plain').write_bytes(b'private metadata')
            key = os.urandom(32)
            encrypt_snapshot(root / 'plain', root / 'archive', key, 'sqlite3')
            data = bytearray((root / 'archive').read_bytes())
            data[-1] ^= 1
            (root / 'archive').write_bytes(data)
            with self.assertRaises(InvalidTag):
                decrypt_snapshot(root / 'archive', root / 'restored', key)
            self.assertFalse((root / 'restored').exists())
            self.assertEqual({p.name for p in root.iterdir()}, {'plain', 'archive'})

    def test_wrong_key_and_existing_output_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'plain').write_bytes(b'test')
            key = os.urandom(32)
            encrypt_snapshot(root / 'plain', root / 'archive', key, 'sqlite3')
            with self.assertRaises(InvalidTag):
                decrypt_snapshot(root / 'archive', root / 'restore', os.urandom(32))
            with self.assertRaises(FileExistsError):
                decrypt_snapshot(root / 'archive', root / 'plain', key)
            self.assertEqual((root / 'plain').read_bytes(), b'test')


class OffsiteDatabaseBackupTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.archive = Path(directory.name) / 'encrypted-backup.tsbackup'
        self.archive.write_bytes(b'synthetic encrypted backup')
        self.client = boto3.client(
            's3', region_name='us-east-1', aws_access_key_id='synthetic', aws_secret_access_key='synthetic',
            config=Config(request_checksum_calculation='when_required'),
        )
        self.addCleanup(self.client.close)
        self.target = {'Bucket': 'private-snapshots', 'Key': 'backups/archive.tsbackup'}

    def test_single_part_write_is_conditional_and_confirms_the_remote_archive(self):
        metadata = {'sha256': digest(self.archive)}
        with Stubber(self.client) as stub:
            stub.add_response('put_object', {}, {
                **self.target, 'Body': ANY, 'Metadata': metadata, 'IfNoneMatch': '*',
            })
            stub.add_response('head_object', {'ContentLength': self.archive.stat().st_size, 'Metadata': metadata}, self.target)

            upload_encrypted_archive(self.client, self.archive, self.target['Bucket'], self.target['Key'])
            stub.assert_no_pending_responses()

    def test_single_part_collision_preserves_the_local_archive(self):
        original = self.archive.read_bytes()
        with Stubber(self.client) as stub:
            stub.add_client_error('put_object', 'PreconditionFailed', http_status_code=412, expected_params={
                **self.target, 'Body': ANY, 'Metadata': {'sha256': digest(self.archive)}, 'IfNoneMatch': '*',
            })

            with self.assertRaises(BackupDestinationConflict):
                upload_encrypted_archive(self.client, self.archive, self.target['Bucket'], self.target['Key'])
            stub.assert_no_pending_responses()

        self.assertEqual(self.archive.read_bytes(), original)

    def test_multipart_collision_is_conditional_and_aborts_unpublished_parts(self):
        with self.archive.open('r+b') as archive:
            archive.truncate(9 * 1024**2)
        upload = {**self.target, 'UploadId': 'synthetic-multipart'}
        with Stubber(self.client) as stub:
            stub.add_response('create_multipart_upload', {'UploadId': upload['UploadId']}, {
                **self.target, 'Metadata': {'sha256': digest(self.archive)},
            })
            for etag in ('first', 'second'):
                stub.add_response('upload_part', {'ETag': etag}, {**upload, 'PartNumber': ANY, 'Body': ANY})
            stub.add_client_error('complete_multipart_upload', 'PreconditionFailed', http_status_code=412,
                                  expected_params={**upload, 'MultipartUpload': ANY, 'IfNoneMatch': '*'})
            stub.add_response('abort_multipart_upload', {}, upload)

            with self.assertRaises(BackupDestinationConflict):
                upload_encrypted_archive(self.client, self.archive, self.target['Bucket'], self.target['Key'])
            stub.assert_no_pending_responses()

        self.assertEqual(self.archive.stat().st_size, 9 * 1024**2)
