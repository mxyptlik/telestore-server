"""Telegram traffic is AES-IGE encrypted by Telethon. Without cryptg (or a usable OpenSSL)
Telethon silently falls back to pure Python: about 0.04 MB/s measured on a laptop."""
import os

from telethon.crypto import AES
from telethon.crypto import aes as telethon_aes


def test_fast_encryption_is_installed_and_agrees_with_pure_python(monkeypatch):
    assert telethon_aes.cryptg is not None, 'cryptg is missing: pip install -r requirements.txt'
    key, iv, data = os.urandom(32), os.urandom(32), os.urandom(4096)
    fast = AES.encrypt_ige(data, key, iv)
    assert AES.decrypt_ige(fast, key, iv) == data
    monkeypatch.setattr(telethon_aes, 'cryptg', None)
    monkeypatch.setattr(telethon_aes.libssl, 'encrypt_ige', None)
    monkeypatch.setattr(telethon_aes.libssl, 'decrypt_ige', None)
    assert AES.encrypt_ige(data, key, iv) == fast
    assert AES.decrypt_ige(fast, key, iv) == data
