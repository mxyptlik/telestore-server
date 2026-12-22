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

from dataclasses import dataclass, field
from typing import Callable, Iterable

from core import crashpoints


def known_crashpoints() -> list[str]:
    """Every crashpoint registered by imported production modules, sorted."""
    import files.views  # noqa: F401 - registers the upload/receipt crashpoints
    return sorted(crashpoints.KNOWN_CRASHPOINTS)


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
