"""Adaptive concurrency controller: bounds, convergence and simulated networks."""
import random

import pytest

from telestore.adaptive import MIB, AdaptiveController, parse_retry_after


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Network:
    """Shared link: each stream is capped, and all streams share a capacity."""

    def __init__(self, capacity, per_stream, rtt=0.05, error_rate=lambda t: 0.0, retry_after=None):
        self.capacity = capacity if callable(capacity) else (lambda t, c=capacity: c)
        self.per_stream = per_stream
        self.rtt = rtt
        self.error_rate = error_rate
        self.retry_after = retry_after


def simulate(network, total, *, server_max=None, chunk_max=16 * MIB, dt=0.01, limit=3600, seed=1):
    clock = Clock()
    rng = random.Random(seed)
    controller = AdaptiveController(server_max_parallel=server_max, chunk_max_bytes=chunk_max,
                                    clock=clock, rng=rng.random)
    pending, inflight, done = [], [], 0
    dispatched = 0
    levels, errors = [], 0
    while done < total and clock.now < limit:
        if controller.delay() == 0:
            while len(inflight) < controller.concurrency and (pending or dispatched < total):
                if pending:
                    size = pending.pop()
                else:
                    size = controller.next_chunk_size(total - dispatched)
                    dispatched += size
                assert controller.chunk_min <= size <= controller.chunk_max or size == total - dispatched + size
                inflight.append({'size': size, 'left': float(size), 'start': clock.now})
        active = [c for c in inflight if clock.now >= c['start'] + network.rtt]
        if active:
            rate = min(network.per_stream, network.capacity(clock.now) / len(active))
            for chunk in active:
                chunk['left'] -= rate * dt
        clock.now += dt
        for chunk in [c for c in inflight if c['left'] <= 0]:
            inflight.remove(chunk)
            if rng.random() < network.error_rate(clock.now):
                errors += 1
                pending.append(chunk['size'])
                controller.on_failure(retry_after=network.retry_after)
            else:
                done += chunk['size']
                controller.on_success(chunk['size'], clock.now - chunk['start'])
        controller.record_progress(done)
        levels.append(controller.concurrency)
        assert 1 <= controller.concurrency <= controller.max_concurrency
        assert controller.chunk_min <= controller.chunk_size <= controller.chunk_max
    assert done >= total, 'simulated upload did not finish'
    return controller, levels, clock.now, errors


def tail_mean(levels, fraction=0.5):
    tail = levels[int(len(levels) * (1 - fraction)):]
    return sum(tail) / len(tail)


def test_steady_fast_link_converges_near_the_capacity_knee():
    network = Network(capacity=40 * MIB, per_stream=10 * MIB)
    controller, levels, elapsed, _ = simulate(network, 1024 * MIB)
    assert 3.3 <= tail_mean(levels) <= 5.2
    assert controller.throughput >= 0.8 * 40 * MIB
    assert elapsed < 1024 / 40 * 1.35
    # Chunks grow to the server maximum because one stream is fast.
    assert controller.chunk_size == 16 * MIB


def test_steady_slow_link_stays_low_and_uses_small_chunks():
    network = Network(capacity=1 * MIB, per_stream=1 * MIB)
    controller, levels, _, _ = simulate(network, 40 * MIB)
    assert tail_mean(levels) <= 2.6
    assert MIB <= controller.chunk_size <= 4 * MIB
    assert 2 <= controller.chunk_size / controller.stream_speed <= 5 or controller.chunk_size == MIB


def test_high_latency_link_opens_up_to_the_maximum():
    network = Network(capacity=100 * MIB, per_stream=2 * MIB, rtt=1.0)
    controller, levels, _, _ = simulate(network, 400 * MIB)
    assert max(levels) == 6
    assert tail_mean(levels) >= 5


def test_server_limit_and_escape_hatch_bound_concurrency():
    network = Network(capacity=100 * MIB, per_stream=2 * MIB, rtt=1.0)
    _, levels, _, _ = simulate(network, 100 * MIB, server_max=3)
    assert max(levels) == 3
    single = AdaptiveController(max_parallel=1)
    assert (single.concurrency, single.max_concurrency) == (1, 1)
    tiny = AdaptiveController(chunk_max_bytes=4)
    assert tiny.chunk_min == tiny.chunk_max == tiny.chunk_size == 4


def test_bursty_link_stays_bounded_and_finishes():
    network = Network(capacity=lambda t: 20 * MIB if int(t / 5) % 2 == 0 else 2 * MIB, per_stream=5 * MIB)
    controller, levels, _, errors = simulate(network, 200 * MIB)
    assert errors == 0
    assert set(levels) <= set(range(1, 7))
    assert controller.speed and controller.speed > 0


def test_rising_errors_drive_concurrency_down():
    network = Network(capacity=40 * MIB, per_stream=10 * MIB, error_rate=lambda t: min(0.6, t / 20))
    controller, levels, _, errors = simulate(network, 400 * MIB, limit=20000)
    assert errors > 10
    assert tail_mean(levels, 0.3) <= 2.0


def test_429_with_retry_after_halves_and_waits_at_least_that_long():
    clock = Clock()
    controller = AdaptiveController(clock=clock, rng=lambda: 0.5)
    controller.concurrency = 6
    delay = controller.on_failure(retry_after=7)
    assert controller.concurrency == 3
    assert 7 <= delay <= 7.7
    assert controller.delay() == pytest.approx(delay)
    clock.now = 7.0
    assert controller.delay() > 0
    clock.now = 8.0
    assert controller.delay() == 0
    controller.on_failure()
    controller.on_failure()
    assert controller.concurrency == 1  # never below one
    assert controller.consecutive_errors == 3


def test_backoff_without_retry_after_grows_and_is_capped():
    clock = Clock()
    controller = AdaptiveController(clock=clock, rng=lambda: 1.0)
    delays = [controller.on_failure() for _ in range(10)]
    assert delays[:4] == [0.5, 1.0, 2.0, 4.0]
    assert max(delays) == 30.0
    controller.on_success(MIB, 1.0)
    assert controller.consecutive_errors == 0


def test_timeouts_shrink_chunks_but_not_below_one_mebibyte():
    controller = AdaptiveController(rng=lambda: 0.0)
    for _ in range(10):
        controller.on_failure(timeout=True)
    assert controller.chunk_size == MIB


def test_speed_and_eta_are_smoothed_from_progress():
    clock = Clock()
    controller = AdaptiveController(clock=clock)
    assert controller.eta(100) is None
    for second in range(1, 6):
        clock.now = second
        controller.record_progress(second * 2 * MIB)
    assert controller.speed == pytest.approx(2 * MIB)
    assert controller.eta(10 * MIB) == pytest.approx(5.0)


def test_parse_retry_after():
    assert parse_retry_after('3') == 3.0
    assert parse_retry_after(' 1.5 ') == 1.5
    assert parse_retry_after('Wed, 21 Oct 2015 07:28:00 GMT') is None
    assert parse_retry_after('-1') is None
    assert parse_retry_after('99999') == 300.0
    assert parse_retry_after(None) is None


# Same event script and expected states as frontend/tests/lib/adaptiveUpload.test.ts.
GOLDEN_EVENTS = (
    [('ok', 8, 4.0)] * 5          # settle at 2, measure, probe 3
    + [('ok', 8, 6.0)] * 6        # no throughput gain at 3 -> back to 2, hold
    + [('ok', 8, 4.0)] * 11       # hold two windows, then probe again
    + [('ok', 8, 1.0)] * 4        # fast stream -> larger chunks
    + [('fail', 0, 0.0)]          # halve
    + [('timeout', 0, 0.0)]       # halve again and shrink chunks
    + [('ok', 2, 9.0)] * 3        # slow stream -> smaller chunks
)


def run_golden():
    clock = Clock()
    controller = AdaptiveController(clock=clock, rng=lambda: 0.5, chunk_max_bytes=16 * MIB)
    states = []
    for index, (kind, mib, seconds) in enumerate(GOLDEN_EVENTS):
        clock.now = float(index)
        if kind == 'ok':
            controller.on_success(mib * MIB, seconds)
        else:
            controller.on_failure(timeout=kind == 'timeout')
        states.append((controller.concurrency, controller.chunk_size // 1024))
    return states


GOLDEN_STATES = [
    (2, 8192), (2, 8192), (2, 8192), (2, 8192), (3, 8192), (3, 8192), (3, 8192), (3, 4736), (3, 4736),
    (3, 4736), (2, 4736), (2, 4736), (2, 4736), (2, 4736), (2, 4736), (2, 4736), (2, 4736), (2, 4736),
    (2, 4736), (2, 4736), (2, 4736), (2, 4736), (2, 9472), (2, 15488), (2, 15488), (3, 15488), (1, 15488),
    (1, 7744), (1, 14272), (1, 14272), (1, 7296),
]


def test_golden_trace_matches_the_browser_implementation():
    assert run_golden() == GOLDEN_STATES
