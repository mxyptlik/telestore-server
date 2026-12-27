"""L4: properties of the adaptive upload controller (INV-ADP-001, INV-ADP-003) and the
cross-language differential fixture for INV-ADP-002.

The differential fixture (frontend/tests/fixtures/adaptive-differential.json) holds
seeded random event scripts and the exact trace the Python controller produces;
frontend/tests/lib/adaptiveDifferential.test.ts replays every script through the
TypeScript controller and must produce the same trace. Regenerate it after an
intentional algorithm change with:

    TELESTORE_REGENERATE_FIXTURES=1 python -m pytest sdk/python/tests/test_eval_adaptive_properties.py
"""
from __future__ import annotations

import json
import math
import os
import random
from collections import Counter
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

from telestore.adaptive import (
    BACKOFF_MAX_SECONDS, HARD_MAX_CONCURRENCY, MIB, AdaptiveController, parse_retry_after,
)

PROFILE = os.environ.get('HYPOTHESIS_PROFILE', 'ci')
settings.register_profile('ci', max_examples=200, deadline=None, derandomize=True,
                          suppress_health_check=[HealthCheck.too_slow])
settings.register_profile('nightly', max_examples=5000, deadline=None, print_blob=True,
                          suppress_health_check=[HealthCheck.too_slow])
settings.register_profile('dev', max_examples=20, deadline=None)
settings.load_profile(PROFILE if PROFILE in ('ci', 'nightly', 'dev') else 'ci')

# mutmut runs a copy of this file one folder deeper, so look for the repository root.
HERE = Path(__file__).resolve()
FIXTURE = (next((folder for folder in HERE.parents if (folder / 'frontend' / 'tests').is_dir()), HERE.parent)
           / 'frontend' / 'tests' / 'fixtures' / 'adaptive-differential.json')

success = st.tuples(st.just('ok'), st.integers(1, 64 * MIB), st.floats(0.0, 120.0))
failure = st.tuples(st.sampled_from(['fail', 'timeout']), st.just(0), st.just(0.0))
retry = st.tuples(st.just('retry'), st.just(0), st.floats(0.0, 400.0))
events = st.lists(st.one_of(success, success, success, failure, retry), max_size=80)
options = st.fixed_dictionaries({
    'server_max_parallel': st.one_of(st.none(), st.integers(-2, 12)),
    'max_parallel': st.one_of(st.none(), st.integers(-2, 12)),
    'chunk_max_bytes': st.integers(1, 128 * MIB),
    'initial_chunk_bytes': st.one_of(st.none(), st.integers(1, 256 * MIB)),
})


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def drive(opts, script, rngs=None):
    """Run a script; return the per-event trace. ``rngs`` replays recorded random draws."""
    clock = Clock()
    draws = iter(rngs) if rngs is not None else None
    taken = []

    def rng():
        value = next(draws) if draws is not None else random.random()
        taken.append(value)
        return value

    controller = AdaptiveController(clock=clock, rng=rng, **opts)
    trace = []
    for index, (kind, nbytes, seconds) in enumerate(script):
        clock.now = float(index)
        delay = None
        if kind == 'ok':
            controller.on_success(nbytes, seconds)
        elif kind == 'retry':
            delay = controller.on_failure(retry_after=seconds)
        else:
            delay = controller.on_failure(timeout=kind == 'timeout')
        trace.append({'concurrency': controller.concurrency, 'chunk': controller.chunk_size,
                      'delay': delay, 'decisions': len(controller.decisions)})
    return controller, trace, taken


@pytest.mark.invariant('INV-ADP-001')
@given(opts=options, script=events)
def test_controller_stays_within_its_bounds(opts, script):
    controller, trace, _ = drive(opts, script)
    limit = HARD_MAX_CONCURRENCY
    for bound in (opts['server_max_parallel'], opts['max_parallel']):
        if bound is not None:
            limit = min(limit, bound)
    assert controller.max_concurrency == max(1, limit)
    for state in trace:
        assert 1 <= state['concurrency'] <= controller.max_concurrency
        assert controller.chunk_min <= state['chunk'] <= controller.chunk_max
        assert state['chunk'] <= opts['chunk_max_bytes']  # never above the server maximum
    for reason, level, _chunk in controller.decisions:
        assert reason in {'probe', 'probe-rejected', 'latency-rise', 'backoff'}
        assert 1 <= level <= controller.max_concurrency


@pytest.mark.invariant('INV-ADP-001')
@given(opts=options, script=events)
def test_concurrency_changes_one_step_up_or_halves_down(opts, script):
    controller, trace, _ = drive(opts, script)
    before = min(2, controller.max_concurrency)
    for (kind, _n, _s), state in zip(script, trace):
        after = state['concurrency']
        if kind == 'ok':
            assert after - before in (-1, 0, 1)
        else:
            assert after == max(1, before // 2)
        before = after


@pytest.mark.invariant('INV-ADP-003')
@given(opts=options, script=events)
def test_failures_back_off_and_honour_retry_after(opts, script):
    controller, trace, _ = drive(opts, script)
    errors = 0
    for (kind, _n, seconds), state in zip(script, trace):
        if kind == 'ok':
            errors = 0
            continue
        errors += 1
        delay = state['delay']
        assert delay is not None and delay >= 0
        if kind == 'retry':
            assert seconds <= delay <= seconds * 1.1 + 1e-9  # never sooner than the server asked
        else:
            ceiling = min(BACKOFF_MAX_SECONDS, 0.5 * 2 ** (errors - 1))
            assert ceiling * 0.5 - 1e-9 <= delay <= ceiling + 1e-9
    assert controller.delay() >= 0


@pytest.mark.invariant('INV-ADP-003')
@given(st.one_of(st.none(), st.text(max_size=12), st.floats(allow_nan=True), st.integers(-10, 10 ** 6)))
def test_parse_retry_after_is_none_or_bounded(value):
    seconds = parse_retry_after(value)
    assert seconds is None or (0 <= seconds <= 300 and not math.isnan(seconds))


# -- INV-ADP-002: the differential fixture --------------------------------------------------

def build_fixture(count=60, seed=20261219):
    """Seeded scenarios for the differential replay.

    Two kinds of script: arbitrary random events (odd sizes and timings, to expose
    rounding differences), and a simulated link whose capacity is shared by the
    chunks in flight, with occasional capacity drops. The link drives the
    controller through probes that pay off, probes that do not, latency rises at
    full concurrency and hold windows, so every decision path is replayed.
    """
    rnd = random.Random(seed)
    scenarios = []
    for number in range(count):
        opts = {
            'server_max_parallel': rnd.choice([None, 1, 2, 3, 4, 6, 8]),
            'max_parallel': rnd.choice([None, None, 2, 3, 5]),
            'chunk_max_bytes': rnd.choice([4 * MIB, 16 * MIB, 64 * MIB, 3 * MIB + 12345]),
            'initial_chunk_bytes': rnd.choice([None, 1 * MIB, 8 * MIB, 32 * MIB + 777]),
        }
        simulated = number % 2 == 1
        clock = Clock()
        recorded = []

        def rng():
            value = round(rnd.random(), 6)
            recorded.append(value)
            return value

        controller = AdaptiveController(clock=clock, rng=rng, **opts)
        capacity = rnd.choice([2, 8, 32]) * MIB  # bytes/s shared by all streams
        script, trace = [], []
        for index in range(rnd.randint(40, 140) if simulated else rnd.randint(5, 40)):
            clock.now = float(index)
            roll = rnd.random()
            before = len(controller.decisions)
            delay = None
            if roll < (0.88 if simulated else 0.8):
                if simulated:
                    if rnd.random() < 0.04:
                        capacity = max(MIB // 2, capacity // rnd.choice([2, 3]))  # congestion
                    elif rnd.random() < 0.04:
                        capacity = capacity * 2
                    nbytes = controller.next_chunk_size()
                    per_stream = capacity / controller.concurrency * (1 - 0.15 * (controller.concurrency > 3))
                    seconds = round(nbytes / per_stream * rnd.uniform(0.9, 1.1) + 0.05, 6)
                else:
                    nbytes = rnd.randint(1, 32 * MIB)
                    seconds = round(rnd.uniform(0, 30), 6)
                event = ['ok', nbytes, seconds]
                controller.on_success(nbytes, seconds)
            elif roll < 0.95:
                event = [rnd.choice(['fail', 'timeout']), 0, 0]
                delay = controller.on_failure(timeout=event[0] == 'timeout')
            else:
                retry_after = rnd.choice([None, -1, 0, 1, 2.5, 30, 500])
                event = ['retry', 0, retry_after]
                delay = controller.on_failure(retry_after=retry_after)
            script.append(event)
            reason = controller.decisions[-1][0] if len(controller.decisions) > before else None
            trace.append([controller.concurrency, controller.chunk_size, delay, reason])
        scenarios.append({'options': opts, 'events': script, 'rng': recorded, 'trace': trace})
    retry_after = ['3', ' 1.5 ', '', '-1', '0', '99999', '1e2', 'abc', '0x10', '1_000', 'Infinity', 'NaN',
                   '\u0663', '+5', '.5', '5.', ' ']
    reasons = Counter(step[3] for scenario in scenarios for step in scenario['trace'] if step[3])
    return {
        'generated_by': 'sdk/python/tests/test_eval_adaptive_properties.py',
        'decision_reasons': dict(sorted(reasons.items())),
        'scenarios': scenarios,
        'retry_after': [[value, parse_retry_after(value)] for value in retry_after],
    }


@pytest.mark.invariant('INV-ADP-002')
def test_differential_fixture_is_current():
    fixture = build_fixture()
    # The replay is only as strong as the paths it reaches.
    assert set(fixture['decision_reasons']) == {'probe', 'probe-rejected', 'latency-rise', 'backoff'}
    if os.environ.get('TELESTORE_REGENERATE_FIXTURES') == '1':
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(fixture, separators=(',', ':')) + '\n', encoding='utf-8')
    if not FIXTURE.exists():
        pytest.skip('frontend fixture not present (SDK-only checkout)')
    assert json.loads(FIXTURE.read_text(encoding='utf-8')) == json.loads(json.dumps(fixture)), (
        'Python controller changed: regenerate the fixture and make the TypeScript controller match')
