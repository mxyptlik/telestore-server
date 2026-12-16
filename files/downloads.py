from dataclasses import dataclass
import re


class UnsatisfiableRange(ValueError):
    """Raised when an HTTP byte range cannot be served for a file."""


@dataclass(frozen=True)
class ByteRange:
    start: int
    end: int
    total: int
    partial: bool

    @property
    def length(self):
        return max(0, self.end - self.start + 1)

    @property
    def content_range(self):
        return f"bytes {self.start}-{self.end}/{self.total}"


def parse_byte_range(value, total_size):
    """Parse one RFC 7233-style byte range against a known file size."""
    if total_size < 0:
        raise ValueError("total_size must not be negative")
    if not value:
        return ByteRange(0, total_size - 1, total_size, partial=False)
    if total_size == 0 or "," in value:
        raise UnsatisfiableRange("Only one satisfiable byte range is supported")

    match = re.fullmatch(r"bytes=(\d*)-(\d*)", value.strip())
    if not match or not any(match.groups()):
        raise UnsatisfiableRange("Invalid byte range")

    start_text, end_text = match.groups()
    try:
        if not start_text:
            suffix_length = int(end_text)
            if suffix_length <= 0:
                raise UnsatisfiableRange("Invalid suffix byte range")
            start = max(0, total_size - suffix_length)
            end = total_size - 1
        else:
            start = int(start_text)
            if start >= total_size:
                raise UnsatisfiableRange("Byte range starts beyond the file")
            end = total_size - 1 if not end_text else min(int(end_text), total_size - 1)
            if end < start:
                raise UnsatisfiableRange("Byte range ends before it starts")
    except ValueError as exc:
        raise UnsatisfiableRange("Invalid numeric byte range") from exc

    return ByteRange(start, end, total_size, partial=True)
