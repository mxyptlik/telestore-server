"""The resumable SHA-256 of split uploads equals hashlib on both of its paths.

The pure-Python path runs only where OpenSSL's low-level functions are missing,
so nothing else in the suite would notice if it were wrong.
"""
import ctypes
import hashlib
import json
import random
from unittest.mock import patch

import pytest
from hypothesis import given, settings as hsettings, strategies as st

from files.parts import hashing
from files.parts.hashing import ResumableSha256, hash_file_into, sha256_file

pytestmark = pytest.mark.invariant('INV-PRT-001')
BACKENDS = [pytest.param(False, id='default'), pytest.param(True, id='python')]
needs_openssl = pytest.mark.skipif(not hashing.fast_backend_available(),
                                   reason='OpenSSL SHA256 functions are unavailable')
DATA = random.Random(21).randbytes(700)
# Around the 64-byte block and the 56-byte point where the padding needs a second block.
EDGES = [0, 1, 54, 55, 56, 57, 63, 64, 65, 119, 120, 127, 128, 129, 700]


def digest_in_pieces(pieces, force_python):
    """Hash the pieces with a trip through JSON (the database column) after each."""
    state = None
    for piece in pieces:
        running = ResumableSha256.from_state(state, force_python=force_python)
        running.update(piece)
        state = json.loads(json.dumps(running.state()))
    return ResumableSha256.from_state(state, force_python=force_python)


@pytest.mark.parametrize('force_python', BACKENDS)
@pytest.mark.parametrize('size', EDGES)
def test_digest_equals_hashlib_at_block_edges(size, force_python):
    running = digest_in_pieces([DATA[:size // 3], DATA[size // 3:size]], force_python)
    assert running.hexdigest() == hashlib.sha256(DATA[:size]).hexdigest()
    assert running.hexdigest() == hashlib.sha256(DATA[:size]).hexdigest()      # asking changes nothing
    assert running.bytes_hashed == running.state()['n'] == size


@hsettings(deadline=None, max_examples=40)
@given(st.lists(st.binary(max_size=200), max_size=6), st.booleans())
def test_any_split_gives_the_digest_of_the_whole(pieces, force_python):
    assert digest_in_pieces(pieces, force_python).hexdigest() == hashlib.sha256(b''.join(pieces)).hexdigest()


@pytest.mark.parametrize('kind', [bytes, bytearray, memoryview])
@pytest.mark.parametrize('force_python', BACKENDS)
def test_accepts_every_bytes_like_object(kind, force_python):
    running = ResumableSha256(force_python=force_python)
    running.update(kind(DATA))
    assert running.hexdigest() == hashlib.sha256(DATA).hexdigest()


def test_force_python_never_uses_openssl():
    with patch.object(hashing, '_openssl_update', side_effect=AssertionError('used OpenSSL')):
        running = ResumableSha256(force_python=True)
        running.update(b'abc')
    assert running.hexdigest() == hashlib.sha256(b'abc').hexdigest()


@needs_openssl
@pytest.mark.parametrize('blocks', [2 ** 20, 2 ** 23 - 1, 2 ** 23, 2 ** 31 + 5])
def test_both_paths_and_openssl_agree_past_the_32_bit_length(blocks):
    """Bit counts of 2**32 and more (files of 512 MiB and up) use the second length word."""
    start = {'h': [index * 0x11111111 for index in range(8)], 'n': blocks * 64, 'tail': ''}
    states = []
    for force_python in (False, True):
        running = ResumableSha256.from_state(start, force_python=force_python)
        running.update(DATA[:100])
        running.update(DATA[100:])
        states.append(running.state())
    assert states[0] == states[1]
    context = hashing._to_ctx(states[0])
    out = ctypes.create_string_buffer(32)
    hashing._OPENSSL.SHA256_Final(out, ctypes.byref(context))
    assert running.hexdigest() == out.raw.hex()


def test_the_exported_state_is_a_copy():
    running = ResumableSha256()
    running.state()['h'][0] = 0
    assert running.hexdigest() == hashlib.sha256(b'').hexdigest()
    assert ResumableSha256().hexdigest() == hashlib.sha256(b'').hexdigest()


GOOD = {'h': [0] * 8, 'n': 65, 'tail': 'ab'}


@pytest.mark.parametrize('state', [
    {**GOOD, 'h': [0] * 7}, {**GOOD, 'h': [0] * 9}, {**GOOD, 'h': [0] * 7 + [-1]},
    {**GOOD, 'h': [0] * 7 + [2 ** 32]}, {**GOOD, 'h': ['x'] * 8}, {**GOOD, 'h': None},
    {**GOOD, 'n': 64}, {**GOOD, 'n': 66}, {**GOOD, 'n': -63}, {**GOOD, 'n': 'many'},
    {**GOOD, 'tail': ''}, {**GOOD, 'tail': 'zz'}, {**GOOD, 'tail': None},
    {'n': 65, 'tail': 'ab'}, {'h': [0] * 8, 'tail': 'ab'}, {'h': [0] * 8, 'n': 65},
])
def test_a_damaged_state_is_refused(state):
    with pytest.raises(ValueError, match='^invalid SHA-256 state$'):
        ResumableSha256.from_state(state)


def test_the_largest_words_are_valid():
    state = {**GOOD, 'h': [0xffffffff] * 8}
    assert ResumableSha256.from_state(state).state() == state


@pytest.mark.parametrize('chunk', [7, 64, 700, 8 * 1024 * 1024])
def test_hashing_a_file_continues_the_running_state(tmp_path, chunk):
    path = tmp_path / 'part'
    path.write_bytes(DATA[100:])
    before = ResumableSha256()
    before.update(DATA[:100])
    state, own = hash_file_into(before.state(), path, expected_size=600, chunk=chunk)
    assert own == hashlib.sha256(DATA[100:]).hexdigest()
    assert ResumableSha256.from_state(state).hexdigest() == hashlib.sha256(DATA).hexdigest()
    assert sha256_file(path, expected_size=600, chunk=chunk) == own
    fresh, _ = hash_file_into(None, path, expected_size=600, chunk=chunk)
    assert ResumableSha256.from_state(fresh).hexdigest() == own


@pytest.mark.parametrize('expected, held', [(699, 700), (701, 700), (350, 400)])
def test_a_staged_file_of_the_wrong_size_is_refused(tmp_path, expected, held):
    path = tmp_path / 'part'
    path.write_bytes(DATA)
    message = f'^staged part holds {held} bytes, expected {expected}$'     # 400: stops at the first extra chunk
    with pytest.raises(ValueError, match=message):
        hash_file_into(None, path, expected_size=expected, chunk=100)
    with pytest.raises(ValueError, match=message):
        sha256_file(path, expected_size=expected, chunk=100)


def test_the_fast_path_is_reported_only_when_a_library_was_loaded():
    with patch.object(hashing, '_OPENSSL', None):
        assert not hashing.fast_backend_available()
    with patch.object(hashing, '_OPENSSL', object()):
        assert hashing.fast_backend_available()


def test_without_a_usable_library_there_is_no_fast_path(tmp_path):
    junk = tmp_path / 'not-a-library'
    junk.write_bytes(b'junk')
    for candidates in ([], [str(junk)], [str(tmp_path / 'missing')]):
        with patch.object(hashing, '_candidate_libraries', return_value=iter(candidates)):
            assert hashing._load_openssl() is None


@needs_openssl
def test_a_library_that_fails_the_self_test_is_not_trusted():
    with patch.object(hashing, '_finish', return_value='0' * 64):
        assert hashing._load_openssl() is None
    with patch.object(hashing, '_openssl_update', side_effect=OSError):
        assert hashing._load_openssl() is None


@needs_openssl
def test_an_unusable_candidate_does_not_hide_a_good_one(tmp_path):
    good = hashing._OPENSSL._name
    with patch.object(hashing, '_candidate_libraries', return_value=iter([str(tmp_path / 'missing'), good])):
        assert hashing._load_openssl()._name == good
