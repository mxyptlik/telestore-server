"""A SHA-256 whose intermediate state can be saved in the database.

A split upload deletes each part's staging bytes once the part is stored in
Telegram, so the whole-file SHA-256 cannot be computed at the end. Instead the
server folds each part, in order, into a running SHA-256 and persists the
running state after every part (``ResumableUpload.hash_state``). Any worker
can continue it later, and a crash between parts loses nothing.

Python's ``hashlib`` cannot export its state, so this module keeps the
standard SHA-256 midstate itself: the eight chaining words, the byte count and
the unprocessed tail (< 64 bytes). The fast path runs OpenSSL's SHA256_Update
through ctypes on that exact state; the pure-Python path is a reference
implementation used when OpenSSL's low-level functions are unavailable (slow:
fine for tests, not for production-size parts). Both produce digests equal to
``hashlib.sha256`` (property-tested in tests/files/test_parts_hashing.py).
"""
from __future__ import annotations

import ctypes
import ctypes.util
import glob
import hashlib
import logging
import os
import struct
import sys

logger = logging.getLogger(__name__)

_IV = (0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19)
_K = (
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
)
_MASK = 0xffffffff


def _rotr(value, bits):
    return ((value >> bits) | (value << (32 - bits))) & _MASK


def _compress(h, block):
    w = list(struct.unpack('>16I', block))
    for i in range(16, 64):
        s0 = _rotr(w[i - 15], 7) ^ _rotr(w[i - 15], 18) ^ (w[i - 15] >> 3)
        s1 = _rotr(w[i - 2], 17) ^ _rotr(w[i - 2], 19) ^ (w[i - 2] >> 10)
        w.append((w[i - 16] + s0 + w[i - 7] + s1) & _MASK)
    a, b, c, d, e, f, g, hh = h
    for i in range(64):
        s1 = _rotr(e, 6) ^ _rotr(e, 11) ^ _rotr(e, 25)
        ch = (e & f) ^ (~e & g)
        t1 = (hh + s1 + ch + _K[i] + w[i]) & _MASK
        s0 = _rotr(a, 2) ^ _rotr(a, 13) ^ _rotr(a, 22)
        maj = (a & b) ^ (a & c) ^ (b & c)
        t2 = (s0 + maj) & _MASK
        hh, g, f, e, d, c, b, a = g, f, e, (d + t1) & _MASK, c, b, a, (t1 + t2) & _MASK
    return [(x + y) & _MASK for x, y in zip(h, (a, b, c, d, e, f, g, hh))]


class _SHA256_CTX(ctypes.Structure):
    _fields_ = [('h', ctypes.c_uint32 * 8), ('Nl', ctypes.c_uint32), ('Nh', ctypes.c_uint32),
                ('data', ctypes.c_uint32 * 16), ('num', ctypes.c_uint32), ('md_len', ctypes.c_uint32)]


def _candidate_libraries():
    try:
        import _hashlib  # the OpenSSL that Python itself links
        yield _hashlib.__file__
    except ImportError:
        pass
    if sys.platform == 'win32':
        for folder in (os.path.join(sys.base_prefix, 'DLLs'), os.path.dirname(sys.executable)):
            yield from sorted(glob.glob(os.path.join(folder, 'libcrypto*.dll')), reverse=True)
    found = ctypes.util.find_library('crypto')
    if found:
        yield found


def _load_openssl():
    for path in _candidate_libraries():
        try:
            lib = ctypes.CDLL(path)
            update = lib.SHA256_Update
            final = lib.SHA256_Final
            init = lib.SHA256_Init
        except (OSError, AttributeError):
            continue
        update.argtypes = [ctypes.POINTER(_SHA256_CTX), ctypes.c_char_p, ctypes.c_size_t]
        final.argtypes = [ctypes.c_char_p, ctypes.POINTER(_SHA256_CTX)]
        init.argtypes = [ctypes.POINTER(_SHA256_CTX)]
        # Self-test against hashlib before trusting this library's state layout.
        try:
            sample = bytes(range(256)) * 3
            state = _openssl_update(lib, ResumableSha256._initial(), sample[:100])
            state = _openssl_update(lib, state, sample[100:])
            if _finish(state) != hashlib.sha256(sample).hexdigest():
                continue
        except Exception:  # pragma: no cover - defensive: never trust a broken library
            continue
        return lib
    return None


def _to_ctx(state):
    ctx = _SHA256_CTX()
    for i, word in enumerate(state['h']):
        ctx.h[i] = word
    bits = state['n'] * 8
    ctx.Nl = bits & _MASK
    ctx.Nh = (bits >> 32) & _MASK
    tail = bytes.fromhex(state['tail'])
    ctypes.memmove(ctypes.addressof(ctx) + _SHA256_CTX.data.offset, tail, len(tail))
    ctx.num = len(tail)
    ctx.md_len = 32
    return ctx


def _from_ctx(ctx, total):
    num = ctx.num
    tail = ctypes.string_at(ctypes.addressof(ctx) + _SHA256_CTX.data.offset, num)
    return {'h': [int(word) for word in ctx.h], 'n': total, 'tail': tail.hex()}


def _openssl_update(lib, state, data):
    ctx = _to_ctx(state)
    if data:
        lib.SHA256_Update(ctypes.byref(ctx), bytes(data), len(data))
    return _from_ctx(ctx, state['n'] + len(data))


def _python_update(state, data):
    h = list(state['h'])
    buffer = bytes.fromhex(state['tail']) + bytes(data)
    full = len(buffer) - len(buffer) % 64
    for start in range(0, full, 64):
        h = _compress(h, buffer[start:start + 64])
    return {'h': h, 'n': state['n'] + len(data), 'tail': buffer[full:].hex()}


def _finish(state):
    """Standard SHA-256 padding applied to a saved state (state is not changed)."""
    h = list(state['h'])
    tail = bytes.fromhex(state['tail'])
    padded = tail + b'\x80' + b'\x00' * ((55 - len(tail)) % 64) + struct.pack('>Q', (state['n'] * 8) & ((1 << 64) - 1))
    for start in range(0, len(padded), 64):
        h = _compress(h, padded[start:start + 64])
    return struct.pack('>8I', *h).hex()


_OPENSSL = None


def fast_backend_available() -> bool:
    return _OPENSSL is not None


class ResumableSha256:
    """SHA-256 with a JSON-serialisable state: ``state()`` / ``from_state()``."""

    def __init__(self, state=None, *, force_python=False):
        self._state = self._validated(state) if state else self._initial()
        self._lib = None if force_python else _OPENSSL

    @staticmethod
    def _initial():
        return {'h': list(_IV), 'n': 0, 'tail': ''}

    @staticmethod
    def _validated(state):
        try:
            h = [int(word) for word in state['h']]
            n = int(state['n'])
            tail = bytes.fromhex(state['tail'])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError('invalid SHA-256 state') from exc
        if len(h) != 8 or any(not 0 <= word <= _MASK for word in h) or n < 0 or len(tail) != n % 64:
            raise ValueError('invalid SHA-256 state')
        return {'h': h, 'n': n, 'tail': tail.hex()}

    @classmethod
    def from_state(cls, state, **kwargs):
        return cls(state, **kwargs)

    def update(self, data) -> None:
        if self._lib is not None:
            self._state = _openssl_update(self._lib, self._state, data)
        else:
            self._state = _python_update(self._state, data)

    def state(self) -> dict:
        return {'h': list(self._state['h']), 'n': self._state['n'], 'tail': self._state['tail']}

    @property
    def bytes_hashed(self) -> int:
        return self._state['n']

    def hexdigest(self) -> str:
        return _finish(self._state)


_OPENSSL = _load_openssl()


def hash_file_into(state, path, *, expected_size, chunk=8 * 1024 * 1024):
    """Fold a file into ``state``; also return the file's own sha256.

    Raises ValueError when the file does not hold exactly ``expected_size`` bytes.
    """
    running = ResumableSha256.from_state(state) if state else ResumableSha256()
    own = hashlib.sha256()
    total = 0
    with open(path, 'rb') as source:
        while data := source.read(chunk):
            total += len(data)
            if total > expected_size:
                break
            running.update(data)
            own.update(data)
    if total != expected_size:
        raise ValueError(f'staged part holds {total} bytes, expected {expected_size}')
    return running.state(), own.hexdigest()


def sha256_file(path, *, expected_size, chunk=8 * 1024 * 1024):
    digest = hashlib.sha256()
    total = 0
    with open(path, 'rb') as source:
        while data := source.read(chunk):
            total += len(data)
            if total > expected_size:
                break
            digest.update(data)
    if total != expected_size:
        raise ValueError(f'staged part holds {total} bytes, expected {expected_size}')
    return digest.hexdigest()


if _OPENSSL is None:  # pragma: no cover - depends on the host
    logger.warning('OpenSSL SHA256 functions are unavailable; split uploads use the slow pure-Python hash.')
