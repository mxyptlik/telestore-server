"""Adaptive upload concurrency and chunk sizing (no machine learning).

The controller measures what the connection actually delivers and adjusts
two knobs, in the style of TCP congestion control:

* **How many chunks are in flight** (additive increase, multiplicative
  decrease). It starts at 2. After a measurement window it probes one more
  parallel chunk; if aggregate throughput rose by at least 10% the higher level
  is kept and the next probe follows, otherwise it steps back and holds for a
  while. If throughput is flat while per-chunk latency rises sharply it steps
  down by one. Any error, timeout, HTTP 429 or 5xx halves the level (minimum
  1) and imposes a jittered backoff that honours ``Retry-After``.
* **How large each chunk is**, aiming for each chunk to take about 2-5 seconds
  at the measured per-stream speed, bounded by ``[1 MiB, server maximum]``.

The same measurements provide a smoothed speed and ETA for progress displays.
The browser client (frontend/src/lib/adaptiveUpload.ts) implements the same
algorithm with the same constants; both have matching golden-trace tests.
"""
from __future__ import annotations

import random
import time
from typing import Callable, List, Optional, Tuple

MIB = 1024 * 1024
HARD_MAX_CONCURRENCY = 6
INITIAL_CONCURRENCY = 2
MIN_CHUNK_BYTES = 1 * MIB
DEFAULT_INITIAL_CHUNK_BYTES = 8 * MIB
CHUNK_ALIGN_BYTES = 64 * 1024
TARGET_CHUNK_SECONDS = 3.0
CHUNK_SECONDS_LOW = 2.0
CHUNK_SECONDS_HIGH = 5.0
EWMA_ALPHA = 0.3
GAIN_THRESHOLD = 0.10
LATENCY_RISE = 1.5
HOLD_WINDOWS = 2
BACKOFF_BASE_SECONDS = 0.5
BACKOFF_MAX_SECONDS = 30.0
SPEED_SAMPLE_SECONDS = 0.5


class AdaptiveController:
    """Pure decision logic; the caller performs I/O and reports outcomes.

    Parameters are injectable so tests can drive the controller with a
    simulated clock and deterministic jitter.
    """

    def __init__(
        self,
        *,
        server_max_parallel: Optional[int] = None,
        max_parallel: Optional[int] = None,
        chunk_max_bytes: int = 16 * MIB,
        initial_chunk_bytes: Optional[int] = None,
        clock: Callable[[], float] = time.monotonic,
        rng: Callable[[], float] = random.random,
    ) -> None:
        limit = HARD_MAX_CONCURRENCY
        for bound in (server_max_parallel, max_parallel):
            if bound is not None:
                limit = min(limit, int(bound))
        self.max_concurrency = max(1, limit)
        self.concurrency = min(INITIAL_CONCURRENCY, self.max_concurrency)
        self.chunk_max = max(1, int(chunk_max_bytes))
        self.chunk_min = min(MIN_CHUNK_BYTES, self.chunk_max)
        start = DEFAULT_INITIAL_CHUNK_BYTES if initial_chunk_bytes is None else int(initial_chunk_bytes)
        self.chunk_size = self._clamp_chunk(start)
        self._clock = clock
        self._rng = rng
        self.stream_speed: Optional[float] = None  # bytes/s for one chunk stream
        self.latency: Optional[float] = None  # seconds per chunk (EWMA)
        self.throughput: Optional[float] = None  # aggregate bytes/s (EWMA of windows)
        self.speed: Optional[float] = None  # smoothed progress speed for display
        self.consecutive_errors = 0
        self.backoff_until = 0.0
        self.decisions: List[Tuple[str, int, int]] = []
        self._probe: Optional[Tuple[float, float]] = None
        self._hold = 0
        self._last_tput: Optional[float] = None
        self._baseline_latency: Optional[float] = None
        self._reset_window()
        self._speed_mark: Optional[Tuple[float, int]] = None

    # -- helpers -----------------------------------------------------------
    def _clamp_chunk(self, value: float) -> int:
        value = int(max(self.chunk_min, min(self.chunk_max, value)))
        if value >= CHUNK_ALIGN_BYTES * 2 and value < self.chunk_max:
            value -= value % CHUNK_ALIGN_BYTES
        return max(self.chunk_min, min(self.chunk_max, value))

    def _reset_window(self) -> None:
        self._settle = self.concurrency
        self._window_rates: List[float] = []
        self._window_latencies: List[float] = []

    def _set_level(self, level: int, reason: str) -> None:
        level = max(1, min(self.max_concurrency, level))
        if level != self.concurrency:
            self.concurrency = level
            self.decisions.append((reason, level, self.chunk_size))
        self._reset_window()

    @staticmethod
    def _ewma(current: Optional[float], sample: float) -> float:
        return sample if current is None else current + EWMA_ALPHA * (sample - current)

    # -- public API --------------------------------------------------------
    def next_chunk_size(self, remaining: Optional[int] = None) -> int:
        size = self.chunk_size
        return size if remaining is None else max(1, min(size, int(remaining)))

    def delay(self) -> float:
        """Seconds the caller should wait before dispatching another request."""
        return max(0.0, self.backoff_until - self._clock())

    def on_success(self, nbytes: int, seconds: float) -> None:
        """Report one acknowledged chunk of ``nbytes`` that took ``seconds``."""
        now = self._clock()
        seconds = max(seconds, 1e-3)
        self.consecutive_errors = 0
        self.latency = self._ewma(self.latency, seconds)
        self.stream_speed = self._ewma(self.stream_speed, nbytes / seconds)
        self._resize_chunks()
        if self._settle > 0:
            # Completions of chunks started at the previous level are not
            # evidence about the current level.
            self._settle -= 1
            return
        self._window_rates.append(nbytes / seconds)
        self._window_latencies.append(seconds)
        if len(self._window_latencies) >= max(3, self.concurrency):
            # Aggregate throughput with the pipeline full: level x mean per-chunk
            # rate. Unlike bytes/elapsed it is not skewed by bunched completions.
            count = len(self._window_rates)
            self._decide(self.concurrency * sum(self._window_rates) / count,
                         sum(self._window_latencies) / count)

    def _decide(self, tput: float, lat: float) -> None:
        self.throughput = self._ewma(self.throughput, tput)
        last_tput = self._last_tput
        self._last_tput = tput
        if self._probe is not None:
            base_tput, _base_lat = self._probe
            self._probe = None
            if tput < base_tput * (1 + GAIN_THRESHOLD):
                # The extra parallel chunk did not pay for itself.
                self._hold = HOLD_WINDOWS
                self._last_tput = base_tput
                self._set_level(self.concurrency - 1, 'probe-rejected')
                return
            self._baseline_latency = lat
        if (self._baseline_latency is not None and lat > self._baseline_latency * LATENCY_RISE
                and last_tput is not None and tput < last_tput * (1 + GAIN_THRESHOLD)):
            self._hold = HOLD_WINDOWS
            self._baseline_latency = lat
            self._set_level(self.concurrency - 1, 'latency-rise')
            return
        if self._baseline_latency is None or lat < self._baseline_latency:
            self._baseline_latency = lat
        if self._hold > 0:
            self._hold -= 1
            self._reset_window()
            return
        if self.concurrency < self.max_concurrency:
            self._probe = (tput, lat)
            self._set_level(self.concurrency + 1, 'probe')
            return
        self._reset_window()

    def _resize_chunks(self) -> None:
        if not self.stream_speed:
            return
        expected = self.chunk_size / self.stream_speed
        if CHUNK_SECONDS_LOW <= expected <= CHUNK_SECONDS_HIGH:
            return
        desired = self.stream_speed * TARGET_CHUNK_SECONDS
        desired = max(self.chunk_size / 2, min(self.chunk_size * 2, desired))
        self.chunk_size = self._clamp_chunk(desired)

    def on_failure(self, *, retry_after: Optional[float] = None, timeout: bool = False) -> float:
        """Report a failed chunk (network error, timeout, 429 or 5xx).

        Returns the backoff delay in seconds that was imposed.
        """
        now = self._clock()
        self.consecutive_errors += 1
        self._probe = None
        self._hold = HOLD_WINDOWS
        if timeout:
            self.chunk_size = self._clamp_chunk(self.chunk_size / 2)
        self._set_level(self.concurrency // 2, 'backoff')
        if retry_after is not None and retry_after >= 0:
            delay = float(retry_after) * (1 + 0.1 * self._rng())
        else:
            ceiling = min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2 ** (self.consecutive_errors - 1))
            delay = ceiling * (0.5 + 0.5 * self._rng())
        self.backoff_until = max(self.backoff_until, now + delay)
        return delay

    def record_progress(self, total_sent: int) -> None:
        """Feed cumulative bytes sent (may include partial chunk progress)."""
        now = self._clock()
        if self._speed_mark is None:
            self._speed_mark = (now, total_sent)
            return
        then, sent = self._speed_mark
        if now - then < SPEED_SAMPLE_SECONDS:
            return
        sample = max(0, total_sent - sent) / (now - then)
        self.speed = self._ewma(self.speed, sample)
        self._speed_mark = (now, total_sent)

    def eta(self, remaining_bytes: int) -> Optional[float]:
        speed = self.speed or self.throughput
        if not speed or speed <= 0:
            return None
        return max(0, remaining_bytes) / speed


def parse_retry_after(value) -> Optional[float]:
    """Seconds from a Retry-After header (delta-seconds form only)."""
    if value is None:
        return None
    try:
        seconds = float(str(value).strip())
    except ValueError:
        return None
    if seconds != seconds or seconds < 0:
        return None
    return min(seconds, 300.0)


def take_window_piece(missing, window_end, chunk_size):
    """Pick the next piece of a split upload (Stage 2, INV-PRT-006).

    ``missing`` is the sorted list of ``[start, end)`` ranges still to send;
    ``window_end`` is the first byte the server refuses right now (``None``
    when the receipt has no window). The lowest missing bytes always go first,
    and a piece never crosses ``window_end``. Returns ``(piece, remaining)``
    where ``piece`` is ``(start, end)`` or ``None`` when nothing may be sent
    until the window moves. The browser client has the same function
    (``takeWindowPiece``); both are pinned by the same golden trace.
    """
    remaining = [list(item) for item in missing]
    if not remaining or chunk_size < 1:
        return None, remaining
    start, end = remaining[0]
    if window_end is not None:
        if start >= window_end:
            return None, remaining
        end = min(end, window_end)
    stop = min(end, start + chunk_size)
    if stop >= remaining[0][1]:
        remaining.pop(0)
    else:
        remaining[0][0] = stop
    return (start, stop), remaining
