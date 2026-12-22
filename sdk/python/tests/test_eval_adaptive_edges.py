"""L7 follow-up: exact checks for adaptive-controller behaviour that mutation testing
showed no other test pinned down (docs/evaluation/RESULTS.md, mutation section).
frontend/tests/evaluation/adaptiveEdges.test.ts checks the same cases in the browser.
"""
from __future__ import annotations

import pytest

from telestore.adaptive import MIB, AdaptiveController

pytestmark = pytest.mark.invariant('INV-ADP-001')


def after_backoff_from_six():
    """Level 6 with a measured baseline of 1 s per chunk, then a failure halves it to 3."""
    controller = AdaptiveController(chunk_max_bytes=64 * MIB, clock=lambda: 0.0, rng=lambda: 0.0)
    controller.concurrency = 6
    for _ in range(2):
        controller.on_success(4 * MIB, 1)  # settle
    for _ in range(6):
        controller.on_success(4 * MIB, 1)  # window: 24 MiB/s at 1 s per chunk
    controller.on_failure(retry_after=0)
    assert controller.concurrency == 3
    for _ in range(3):
        controller.on_success(4 * MIB, 1)  # settle at the new level
    return controller


def test_starts_with_no_decisions_recorded_and_no_backoff():
    assert AdaptiveController().decisions == []
    assert AdaptiveController().chunk_max == 16 * MIB
    assert AdaptiveController(clock=lambda: 0.0).delay() == 0


def test_next_chunk_is_capped_at_the_bytes_remaining_never_below_one():
    controller = AdaptiveController(initial_chunk_bytes=8 * MIB, chunk_max_bytes=16 * MIB)
    assert controller.next_chunk_size() == 8 * MIB
    assert controller.next_chunk_size(100) == 100
    assert controller.next_chunk_size(0) == 1
    assert controller.next_chunk_size(64 * MIB) == 8 * MIB


def test_chunks_align_to_64_kib_except_an_unaligned_server_maximum():
    odd = 3 * MIB + 12345
    assert AdaptiveController(chunk_max_bytes=odd, initial_chunk_bytes=64 * MIB).chunk_size == odd
    assert AdaptiveController(chunk_max_bytes=odd, initial_chunk_bytes=2 * MIB + 100).chunk_size == 2 * MIB


@pytest.mark.parametrize('seconds', [2, 3.5, 5])
def test_chunk_size_is_kept_while_a_chunk_takes_2_to_5_seconds_inclusive(seconds):
    controller = AdaptiveController(initial_chunk_bytes=8 * MIB, clock=lambda: 0.0)
    controller.on_success(8 * MIB, seconds)
    assert controller.chunk_size == 8 * MIB


def test_an_empty_acknowledgement_does_not_resize_chunks():
    controller = AdaptiveController(initial_chunk_bytes=8 * MIB, clock=lambda: 0.0)
    controller.on_success(0, 1)
    assert controller.chunk_size == 8 * MIB


def test_steps_down_when_mean_latency_rises_across_window_sizes_with_flat_throughput():
    controller = after_backoff_from_six()
    for _ in range(3):
        controller.on_success(4 * MIB, 1.6)  # 7.5 MiB/s, slower per chunk
    assert controller.concurrency == 2  # one step down, not a halving
    assert controller.decisions[-1][0] == 'latency-rise'


def test_does_not_step_down_for_higher_latency_when_throughput_rose():
    controller = after_backoff_from_six()
    for _ in range(3):
        controller.on_success(16 * MIB, 1.6)  # 30 MiB/s: more than 10% up
    assert controller.concurrency == 3
    assert controller.decisions[-1][0] == 'backoff'


def test_progress_speed_is_sampled_at_most_every_half_second_in_bytes_per_second():
    now = [10.0]
    controller = AdaptiveController(clock=lambda: now[0])
    controller.record_progress(0)
    now[0] = 10.4
    controller.record_progress(MIB)  # too soon: ignored
    assert controller.speed is None
    now[0] = 10.5
    controller.record_progress(2 * MIB)  # exactly 0.5 s later: 4 MiB/s
    assert controller.speed == 4 * MIB
    assert controller.eta(8 * MIB) == 2
    assert controller.eta(-5) == 0
