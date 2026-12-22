"""Run a scenario with a simulated crash at every registered crashpoint (layer L5).

A crash test has three parts, supplied by the caller:

``scenario()``  drives the system (HTTP requests, tasks). It is run once per
                crashpoint with that point armed; when the point is reached a
                ``SimulatedCrash`` (a BaseException) unwinds the stack the way a
                process death would. Database transactions still open at that
                moment roll back, committed ones and fsynced bytes stay.
``recover()``   what happens after the restart: the client retries, workers and
                reconcilers run. Nothing is armed while it runs.
``check()``     the ledger invariants. It must hold after every crash.

Example::

    from tests.support.faults import crash_everywhere

    report = crash_everywhere(
        scenario=lambda: upload_and_finalize(receipt),
        recover=lambda: retry_until_done(receipt),
        check=lambda point: assert_receipt_invariants(receipt),
        setup=make_fresh_receipt,              # optional: new state for each point
        points=crashpoints_matching('chunk_', 'finalize_'),
    )
    report.assert_every_point_reached()

``crash_everywhere`` returns a ``CrashReport`` describing which points were
reached and crashed, so a test can also prove its scenario covers every point.
"""
from __future__ import annotations

import ast
import functools
import importlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable
from unittest.mock import patch

from core import crashpoints

ROOT = Path(__file__).resolve().parents[2]
PRODUCTION_APPS = ('TeleStore', 'authentication', 'core', 'files', 'operations')


def production_crashpoint_calls() -> dict[str, set[str]]:
    """Every ``crashpoint('<name>')`` call in production code: {name: {module, ...}}."""
    calls: dict[str, set[str]] = {}
    for app in PRODUCTION_APPS:
        for path in sorted((ROOT / app).rglob('*.py')):
            text = path.read_text(encoding='utf-8')
            if 'crashpoint(' not in text or path == ROOT / 'core' / 'crashpoints.py':
                continue
            module = '.'.join(path.relative_to(ROOT).with_suffix('').parts)
            for node in ast.walk(ast.parse(text)):
                if not isinstance(node, ast.Call):
                    continue
                if getattr(node.func, 'id', getattr(node.func, 'attr', None)) != 'crashpoint':
                    continue
                name = node.args[0]
                assert isinstance(name, ast.Constant), f'{module}:{node.lineno}: crashpoint name must be a literal'
                calls.setdefault(name.value, set()).add(module)
    return calls


def known_crashpoints() -> list[str]:
    """Every registered crashpoint, after importing each production module that has one."""
    for module in set().union(*production_crashpoint_calls().values()):
        importlib.import_module(module)
    return sorted(crashpoints.KNOWN_CRASHPOINTS)


def exercises_crashpoints(*points: str):
    """Declare which crashpoints a fault test dies at, and hold it to that.

    The test fails unless production code really raised ``SimulatedCrash`` at each
    named point while it ran. ``tests/evaluation/test_crashpoint_coverage.py``
    adds up these declarations over all stages.
    """
    def decorate(test):
        @functools.wraps(test)
        def wrapper(*args, **kwargs):
            died_at: set[str] = set()

            class RecordedCrash(crashpoints.SimulatedCrash):
                def __init__(self, name):
                    super().__init__(name)
                    died_at.add(name)

            with patch.object(crashpoints, 'SimulatedCrash', RecordedCrash):
                result = test(*args, **kwargs)
            assert set(points) <= died_at, f'never crashed at {sorted(set(points) - died_at)}'
            return result
        wrapper.crash_points = frozenset(points)
        return wrapper
    return decorate


def crashpoints_matching(*prefixes: str) -> list[str]:
    return [name for name in known_crashpoints() if not prefixes or name.startswith(prefixes)]


@dataclass
class CrashOutcome:
    point: str
    crashed: bool
    error: BaseException | None = None


@dataclass
class CrashReport:
    outcomes: list[CrashOutcome] = field(default_factory=list)

    @property
    def crashed(self) -> list[str]:
        return [item.point for item in self.outcomes if item.crashed]

    @property
    def not_reached(self) -> list[str]:
        return [item.point for item in self.outcomes if not item.crashed]

    def assert_every_point_reached(self) -> None:
        assert not self.not_reached, f'scenario never reached crashpoints: {self.not_reached}'


def crash_at(point: str, scenario: Callable[[], object], *, times: int = 1) -> CrashOutcome:
    """Run ``scenario`` with ``point`` armed; report whether it crashed there."""
    crashpoints.reset()
    try:
        with crashpoints.armed(point, times=times):
            scenario()
    except crashpoints.SimulatedCrash as crash:
        if str(crash) != point:
            raise
        return CrashOutcome(point, True)
    finally:
        crashpoints.reset()
    return CrashOutcome(point, False)


def crash_everywhere(
    *,
    scenario: Callable[[], object],
    recover: Callable[[], object],
    check: Callable[[str], object],
    setup: Callable[[], object] | None = None,
    points: Iterable[str] | None = None,
) -> CrashReport:
    """Crash ``scenario`` at each point, then ``recover()`` and ``check(point)``."""
    report = CrashReport()
    for point in (known_crashpoints() if points is None else list(points)):
        if setup is not None:
            setup()
        outcome = crash_at(point, scenario)
        report.outcomes.append(outcome)
        try:
            recover()
            check(point)
        except AssertionError as exc:
            raise AssertionError(f'after a crash at {point!r}: {exc}') from exc
    return report
