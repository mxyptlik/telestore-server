"""Named crash points for fault-injection tests (Evaluation Philosophy, layer L5).

Production code marks dangerous moments, usually right before or after a durable
commit or a provider call::

    from core.crashpoints import crashpoint

    crashpoint("part_uploaded_before_commit")

In production nothing is armed, so the call is a dictionary lookup and returns.
Tests arm a point to simulate the process dying there::

    from core.crashpoints import armed, SimulatedCrash

    with armed("part_uploaded_before_commit"):
        with pytest.raises(SimulatedCrash):
            run_the_step()

Names are stable identifiers: use lowercase snake_case, and register every name in
``KNOWN_CRASHPOINTS`` so tests can enumerate them all.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

KNOWN_CRASHPOINTS: set[str] = set()
"""Every crashpoint name used in production code. Add the name when adding a call."""

_lock = threading.Lock()
_armed: dict[str, int] = {}
_hits: dict[str, int] = {}


class SimulatedCrash(BaseException):
    """Raised at an armed crash point.

    It derives from BaseException so ordinary ``except Exception`` handlers cannot
    swallow it, just as they could not swallow a real process death.
    """


def register(*names: str) -> None:
    """Declare crashpoint names (call at import time in the module that uses them)."""
    KNOWN_CRASHPOINTS.update(names)


def crashpoint(name: str) -> None:
    """Crash here if a test armed this point; otherwise do nothing."""
    if not _armed:
        return
    with _lock:
        _hits[name] = _hits.get(name, 0) + 1
        remaining = _armed.get(name)
        if remaining is None:
            return
        if remaining <= 1:
            del _armed[name]
        else:
            _armed[name] = remaining - 1
    raise SimulatedCrash(name)


@contextmanager
def armed(name: str, *, times: int = 1) -> Iterator[None]:
    """Arm ``name`` to crash on its next ``times`` hits within the block."""
    if times < 1:
        raise ValueError("times must be >= 1")
    with _lock:
        _armed[name] = times
    try:
        yield
    finally:
        with _lock:
            _armed.pop(name, None)


def hits(name: str) -> int:
    """How often ``name`` was reached while any point was armed (test diagnostics)."""
    with _lock:
        return _hits.get(name, 0)


def reset() -> None:
    """Disarm everything and clear hit counts (use in test teardown)."""
    with _lock:
        _armed.clear()
        _hits.clear()
