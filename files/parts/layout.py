"""Pure byte arithmetic for split files (no database, no I/O).

Mirrors specs/upload/PartRanges.tla: ``part_layout`` tiles a file into parts
(INV-PRT-002) and ``plan_range`` maps an inclusive byte range onto offset
downloads inside each part (INV-PRT-005). A one-part plan is exactly the
legacy single-message request (INV-PRT-008).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence


class PartLike(Protocol):
    index: int
    offset: int
    size: int


@dataclass(frozen=True)
class PartSpan:
    index: int
    offset: int
    size: int


@dataclass(frozen=True)
class Segment:
    part: object
    offset: int  # first byte inside the part
    length: int


class LayoutError(ValueError):
    """The recorded parts do not tile the file."""


def part_count(size: int, part_size: int) -> int:
    if part_size <= 0:
        raise ValueError('part_size must be positive')
    if size <= 0:
        return 1
    return (size + part_size - 1) // part_size


def part_layout(size: int, part_size: int) -> list[PartSpan]:
    """Split ``size`` bytes into consecutive parts of ``part_size`` (last may be shorter)."""
    count = part_count(size, part_size)
    if size <= 0:
        return [PartSpan(0, 0, 0)]
    return [PartSpan(i, i * part_size, min(part_size, size - i * part_size)) for i in range(count)]


def parts_touched(start: int, end: int, part_size: int) -> range:
    """Indices of the parts holding bytes [start, end) (half-open)."""
    if end <= start:
        return range(0)
    return range(start // part_size, (end - 1) // part_size + 1)


def check_tiling(parts: Sequence[PartLike], size: int) -> None:
    """Raise LayoutError unless the parts are 0..n-1 and cover [0, size) exactly."""
    cursor = 0
    for expected, part in enumerate(parts):
        if part.index != expected:
            raise LayoutError(f'part index {part.index} where {expected} was expected')
        if part.offset != cursor:
            raise LayoutError(f'part {part.index} starts at {part.offset}, not {cursor}')
        if part.size <= 0 and size > 0:
            raise LayoutError(f'part {part.index} is empty')
        cursor += part.size
    if not parts or cursor != size:
        raise LayoutError(f'parts cover {cursor} bytes of a {size}-byte file')


def plan_range(parts: Sequence[PartLike], start: int, end: int) -> list[Segment]:
    """Map the inclusive range [start, end] onto (part, offset inside part, length)."""
    if start < 0 or end < start:
        raise ValueError('invalid range')
    plan = []
    for part in parts:
        part_end = part.offset + part.size - 1
        if part_end < start or part.offset > end:
            continue
        low = max(start, part.offset)
        high = min(end, part_end)
        plan.append(Segment(part, low - part.offset, high - low + 1))
    if not plan or sum(segment.length for segment in plan) != end - start + 1:
        raise LayoutError('range is not covered by the recorded parts')
    return plan
