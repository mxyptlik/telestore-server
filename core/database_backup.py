"""Consistent native database snapshots with authenticated, streaming encryption."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from datetime import datetime, timezone

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

CHUNK = 1024 * 1024
MAGIC = b'TSDB1'
MAX_SIZE = 60 * 1024 ** 3


class BackupDestinationConflict(Exception):
    """The destination refused to create a new backup object at the requested key."""


def read_key(value):
    key = base64.b64decode(value, validate=True)
    if len(key) != 32:
        raise ValueError('DATABASE_BACKUP_KEY must be a base64-encoded 32-byte key.')
    return key


def native_snapshot(database, path, timeout=600):
    engine = database['ENGINE']
    if engine.endswith('sqlite3'):
        source_path = Path(database['NAME']).resolve()
        with closing(sqlite3.connect(source_path.as_uri() + '?mode=ro', uri=True)) as source:
            with closing(sqlite3.connect(path)) as target:
                source.backup(target, pages=256)
                if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise ValueError('SQLite snapshot integrity check failed.')
        return 'sqlite3'
    if engine.endswith('postgresql') or engine.endswith('postgresql_psycopg2'):
        env = os.environ.copy()
        for key, setting in [('PGHOST', 'HOST'), ('PGPORT', 'PORT'), ('PGDATABASE', 'NAME'),
                             ('PGUSER', 'USER'), ('PGPASSWORD', 'PASSWORD')]:
            env[key] = str(database.get(setting, ''))
        env['PGCONNECT_TIMEOUT'] = '10'
        for key in ('sslmode', 'sslrootcert', 'sslcert', 'sslkey'):
            if key in database.get('OPTIONS', {}):
                env['PG' + key.upper()] = str(database['OPTIONS'][key])
        result = subprocess.run(['pg_dump', '--format=custom', '--no-owner', '--no-acl',
                                 '--file', str(path)], env=env, capture_output=True, timeout=timeout)
        if result.returncode:
            raise ValueError('pg_dump failed; check connectivity and client/server compatibility.')
        return 'postgresql'
    raise ValueError('Only SQLite and PostgreSQL native snapshots are supported.')


def digest(path):
    value = hashlib.sha256()
    with open(path, 'rb') as source:
        for chunk in iter(lambda: source.read(CHUNK), b''):
            value.update(chunk)
    return value.hexdigest()


def upload_encrypted_archive(client, path, bucket, key):
    from botocore.exceptions import ClientError
    from s3transfer.manager import TransferManager

    checksum = digest(path)
    events = tuple(f'provide-client-params.s3.{operation}' for operation in ('PutObject', 'CompleteMultipartUpload'))

    def require_new_object(params, **kwargs):
        params['IfNoneMatch'] = '*'

    # The backup command passes a dedicated client. Guard both write paths of managed uploads.
    for event in events:
        client.meta.events.register(event, require_new_object)
    try:
        with TransferManager(client) as transfer:
            transfer.upload(str(path), bucket, key, extra_args={'Metadata': {'sha256': checksum}}).result()
    except ClientError as exc:
        if exc.response.get('ResponseMetadata', {}).get('HTTPStatusCode') in (409, 412):
            raise BackupDestinationConflict('S3 refused to create the backup at this key.') from None
        raise
    finally:
        for event in events:
            client.meta.events.unregister(event, require_new_object)

    head = client.head_object(Bucket=bucket, Key=key)
    if head['ContentLength'] != Path(path).stat().st_size or head.get('Metadata', {}).get('sha256') != checksum:
        raise ValueError('Remote backup confirmation failed; local encrypted archive retained.')


def encrypt_snapshot(source, destination, key, engine):
    source, destination = Path(source), Path(destination)
    if source.stat().st_size > MAX_SIZE:
        raise ValueError('Snapshot exceeds the archive encryption size limit.')
    nonce = os.urandom(12)
    metadata = {'engine': engine, 'created_at': datetime.now(timezone.utc).isoformat(),
                'sha256': digest(source), 'nonce': nonce.hex(), 'size': source.stat().st_size}
    data = json.dumps(metadata, sort_keys=True).encode()
    header = MAGIC + len(data).to_bytes(4, 'big') + data
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(header)
    destination.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
            name = output.name
            output.write(header)
            with source.open('rb') as stream:
                for chunk in iter(lambda: stream.read(CHUNK), b''):
                    output.write(encryptor.update(chunk))
            output.write(encryptor.finalize())
            output.write(encryptor.tag)
            output.flush()
            os.fsync(output.fileno())
        # Atomic, no overwrite publication on the same filesystem.
        os.link(name, destination)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)
    return metadata


def decrypt_snapshot(source, destination, key):
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with source.open('rb') as stream:
            prefix = stream.read(9)
            if prefix[:5] != MAGIC or len(prefix) != 9:
                raise ValueError('Invalid backup format.')
            size = int.from_bytes(prefix[5:], 'big')
            if not 0 < size <= 4096:
                raise ValueError('Invalid backup header.')
            data = stream.read(size)
            metadata = json.loads(data)
            nonce = bytes.fromhex(metadata['nonce'])
            if len(nonce) != 12:
                raise ValueError('Invalid nonce.')
            header = prefix + data
            remaining = source.stat().st_size - len(header) - 16
            if remaining < 0 or remaining > MAX_SIZE:
                raise ValueError('Invalid ciphertext size.')
            stream.seek(-16, os.SEEK_END)
            tag = stream.read(16)
            stream.seek(len(header))
            decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
            decryptor.authenticate_additional_data(header)
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
                name = output.name
                while remaining:
                    chunk = stream.read(min(CHUNK, remaining))
                    if not chunk:
                        raise ValueError('Truncated backup.')
                    remaining -= len(chunk)
                    output.write(decryptor.update(chunk))
                output.write(decryptor.finalize())
                output.flush()
                os.fsync(output.fileno())
        if digest(name) != metadata['sha256'] or os.path.getsize(name) != metadata['size']:
            raise ValueError('Backup manifest validation failed.')
        os.link(name, destination)
        return metadata
    finally:
        if name and os.path.exists(name):
            os.unlink(name)
