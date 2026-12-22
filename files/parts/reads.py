"""Read path for files stored in several parts (INV-PRT-005).

A byte range is mapped onto the parts (layout.plan_range) and served by one
offset download per part, in order. Only the first part's download is opened
before the response starts, so a missing first part becomes an error response;
later parts open lazily as the client reads. One-part files never come here:
they keep the legacy single-message path unchanged (INV-PRT-008).
"""
from __future__ import annotations

from core.models import StoredFilePart

from .layout import LayoutError, check_tiling, plan_range
from .transport import get_transport


def stored_parts(stored_file):
    parts = list(StoredFilePart.objects.filter(file=stored_file).select_related('channel').order_by('index'))
    if len(parts) != stored_file.part_count or any(part.state != StoredFilePart.STATE_STORED for part in parts):
        raise LayoutError('the file has parts that are not stored')
    check_tiling(parts, stored_file.size_bytes)
    return parts


class MultiPartStream:
    """Iterate the bytes of several part downloads as one stream."""

    def __init__(self, plan, transport):
        self._plan = list(plan)
        self._transport = transport
        self._current = None
        self._position = 0
        self._closed = False

    def _open(self, segment):
        part = segment.part
        return self._transport.stream(part.channel.chat_id, part.message_id, part.size,
                                      segment.offset, segment.length)

    def start(self):
        if self._plan:
            self._current = iter(self._open(self._plan[0]))
            self._source = self._current
        return self

    def __iter__(self):
        return self

    def __next__(self):
        while not self._closed:
            if self._current is None:
                if self._position >= len(self._plan):
                    self.close()
                    raise StopIteration
                self._source = self._open(self._plan[self._position])
                self._current = iter(self._source)
            try:
                return next(self._current)
            except StopIteration:
                self._close_current()
                self._position += 1
        raise StopIteration

    def _close_current(self):
        source = getattr(self, '_source', None)
        self._current = None
        self._source = None
        if source is not None and hasattr(source, 'close'):
            source.close()

    def close(self):
        if not self._closed:
            self._closed = True
            self._close_current()


def stream_range(stored_file, start, end, transport=None):
    """Bytes [start, end] (inclusive) of a multi-part file, as a closeable iterator."""
    plan = plan_range(stored_parts(stored_file), start, end)
    return MultiPartStream(plan, transport or get_transport()).start()
