import os
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase
from contextlib import closing
from cryptography.exceptions import InvalidTag
from core.database_backup import native_snapshot, encrypt_snapshot, decrypt_snapshot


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
