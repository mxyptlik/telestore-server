"""Read path across parts (INV-PRT-005) and the one-part identity (INV-PRT-008)."""
import hashlib
import random

import pytest
from django.test import TestCase
from hypothesis import HealthCheck, given, settings as hsettings, strategies as st

from core.models import StoredFile, StoredFilePart
from files.parts.layout import check_tiling, LayoutError, part_count, part_layout, parts_touched, plan_range
from files.parts.reads import MultiPartStream, stream_range
from tests.files.parts_support import FakeTelegram, SplitFixture


def stored_multi_part(test, data, part_size, *, filename='multi.bin'):
    """A ready multi-part file whose parts live in FakeTelegram."""
    layout = part_layout(len(data), part_size)
    stored = StoredFile(file_id=f'tsp_{random.getrandbits(64):x}', message_id=None, original_filename=filename,
                        mime_type='application/octet-stream', size_bytes=len(data), uploader=test.user,
                        channel=test.channel, is_large_file=True, part_count=len(layout), part_size=part_size,
                        content_sha256=hashlib.sha256(data).hexdigest())
    stored._split_parts = True
    stored.save()
    for span in layout:
        piece = data[span.offset:span.offset + span.size]
        message_id = test.telegram._publish(test.channel.chat_id, piece, 'x')
        StoredFilePart.objects.create(file=stored, index=span.index, offset=span.offset, size=span.size,
                                      sha256=hashlib.sha256(piece).hexdigest(), state='stored',
                                      channel=test.channel, message_id=message_id, staging_deleted=True)
    return stored


class FakePart:
    def __init__(self, index, offset, size, message_id):
        self.index, self.offset, self.size, self.message_id = index, offset, size, message_id

        class Channel:
            chat_id = '-1'
        self.channel = Channel()


@pytest.mark.invariant('INV-PRT-005')
@hsettings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(size=st.integers(1, 300), part_size=st.integers(1, 64), data=st.data())
def test_any_range_served_from_parts_equals_the_slice(size, part_size, data):
    content = random.Random(size * 1000 + part_size).randbytes(size)
    telegram = FakeTelegram()
    parts = []
    for span in part_layout(size, part_size):
        message_id = telegram._publish('-1', content[span.offset:span.offset + span.size], 'x')
        parts.append(FakePart(span.index, span.offset, span.size, message_id))
    check_tiling(parts, size)
    start = data.draw(st.integers(0, size - 1))
    end = data.draw(st.integers(start, size - 1))
    plan = plan_range(parts, start, end)
    assert sum(segment.length for segment in plan) == end - start + 1
    served = b''.join(MultiPartStream(plan, telegram).start())
    assert served == content[start:end + 1]


@pytest.mark.invariant('INV-PRT-002')
@given(size=st.integers(0, 500), part_size=st.integers(1, 80))
def test_layout_tiles_the_file(size, part_size):
    layout = part_layout(size, part_size)
    assert sum(span.size for span in layout) == size
    position = 0
    for index, span in enumerate(layout):
        assert (span.index, span.offset) == (index, position)
        assert 0 < span.size <= part_size or size == 0
        position += span.size
    check_tiling(layout, size)


@pytest.mark.invariant('INV-PRT-002')
def test_gaps_and_overlaps_are_rejected():
    with pytest.raises(LayoutError):
        check_tiling([FakePart(0, 0, 4, 1), FakePart(1, 5, 4, 2)], 9)
    with pytest.raises(LayoutError):
        check_tiling([FakePart(0, 0, 5, 1), FakePart(1, 4, 5, 2)], 9)
    with pytest.raises(LayoutError):
        check_tiling([FakePart(0, 0, 5, 1)], 9)


@pytest.mark.invariant('INV-PRT-005')
@pytest.mark.invariant('INV-PRT-002')
def test_layout_edges_and_the_parts_a_chunk_touches():
    """Survivors of the 2026-12-22 mutation sample: empty files, bad part sizes, chunk placement."""
    with pytest.raises(ValueError):
        part_count(10, 0)
    assert (part_count(0, 64), part_count(1, 64), part_count(64, 64), part_count(65, 64)) == (1, 1, 1, 2)
    touched = {span: list(parts_touched(*span, 64)) for span in ((0, 64), (63, 65), (64, 128), (0, 129), (5, 5))}
    assert touched == {(0, 64): [0], (63, 65): [0, 1], (64, 128): [1], (0, 129): [0, 1, 2], (5, 5): []}
    layout = part_layout(9, 4)
    for start, end in ((-1, 2), (3, 2)):
        with pytest.raises(ValueError, match='invalid range'):
            plan_range(layout, start, end)
    for start, end in ((0, 9), (9, 12)):  # partly and wholly past the end
        with pytest.raises(LayoutError):
            plan_range(layout, start, end)


class MultiPartDownloadTests(SplitFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.data = random.Random(9).randbytes(3 * 64 + 10)
        self.stored = stored_multi_part(self, self.data, 64)

    def get(self, range_header=None, path='download'):
        extra = {'HTTP_RANGE': range_header} if range_header else {}
        return self.client.get(f'/files/{path}/{self.stored.file_id}/', **extra)

    def body(self, response):
        return b''.join(response.streaming_content)

    def test_whole_file(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Length'], str(len(self.data)))
        self.assertEqual(self.body(response), self.data)
        self.assertIn(hashlib.sha256(self.data).hexdigest(), response['ETag'])

    def test_edge_ranges(self):
        size = len(self.data)
        cases = {
            'bytes=0-0': (0, 0), f'bytes={size - 1}-{size - 1}': (size - 1, size - 1),
            'bytes=63-64': (63, 64), 'bytes=64-127': (64, 127), 'bytes=10-150': (10, 150),
            'bytes=-5': (size - 5, size - 1), 'bytes=190-': (190, size - 1),
        }
        for header, (start, end) in cases.items():
            with self.subTest(header):
                response = self.get(header)
                self.assertEqual(response.status_code, 206)
                self.assertEqual(response['Content-Range'], f'bytes {start}-{end}/{size}')
                self.assertEqual(self.body(response), self.data[start:end + 1])

    def test_range_past_end_is_416(self):
        response = self.get(f'bytes={len(self.data)}-')
        self.assertEqual(response.status_code, 416)
        self.assertEqual(response['Content-Range'], f'bytes */{len(self.data)}')

    def test_only_touched_parts_are_read(self):
        self.body(self.get('bytes=70-80'))
        parts = dict(StoredFilePart.objects.filter(file=self.stored).values_list('message_id', 'index'))
        self.assertEqual([parts[message_id] for message_id, _, _ in self.telegram.reads], [1])

    def test_missing_part_fails_closed(self):
        StoredFilePart.objects.filter(file=self.stored, index=2).update(state='transferring')
        with self.assertRaises(LayoutError):
            stream_range(self.stored, 0, 10, self.telegram)

    def test_inline_view_streams_the_same_bytes(self):
        response = self.get('bytes=60-70', path='view')
        self.assertEqual(response.status_code, 206)
        self.assertEqual(self.body(response), self.data[60:71])


@pytest.mark.invariant('INV-PRT-008')
class OnePartFileTests(SplitFixture, TestCase):
    def test_legacy_file_gets_a_mirrored_part_and_keeps_its_read_path(self):
        stored = StoredFile.objects.create(file_id='BQAD-legacy', message_id=77, original_filename='a.bin',
                                           size_bytes=12, uploader=self.user, channel=self.channel,
                                           is_large_file=True)
        part = StoredFilePart.objects.get(file=stored)
        self.assertEqual((part.index, part.offset, part.size, part.message_id, part.state),
                         (0, 0, 12, 77, 'stored'))
        stored.message_id = 78
        stored.save()
        part.refresh_from_db()
        self.assertEqual(part.message_id, 78)
        from files import views
        captured = {}

        def legacy_stream(message_id, chat_id, file_size, offset=0, length=None):
            captured.update(message_id=message_id, offset=offset, length=length)
            return iter([b'x' * length])
        from unittest.mock import patch
        with patch.object(views, 'stream_file_via_user_client', side_effect=legacy_stream):
            response = self.client.get(f'/files/download/{stored.file_id}/', HTTP_RANGE='bytes=2-5')
            self.assertEqual(b''.join(response.streaming_content), b'xxxx')
        self.assertEqual(captured, {'message_id': 78, 'offset': 2, 'length': 4})
        self.assertEqual(self.telegram.reads, [])
