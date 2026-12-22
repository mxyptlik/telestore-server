import threading

import pytest

from core import crashpoints
from core.crashpoints import SimulatedCrash, armed, crashpoint


@pytest.fixture(autouse=True)
def _clean():
    crashpoints.reset()
    yield
    crashpoints.reset()


def test_unarmed_crashpoint_does_nothing():
    crashpoint("nothing_armed")
    assert crashpoints.hits("nothing_armed") == 0


def test_armed_crashpoint_raises_once_then_disarms():
    with armed("step_a"):
        with pytest.raises(SimulatedCrash):
            crashpoint("step_a")
        crashpoint("step_a")
    assert crashpoints.hits("step_a") == 1


def test_simulated_crash_is_not_swallowed_by_except_exception():
    def guarded():
        try:
            crashpoint("guarded")
        except Exception:  # noqa: BLE001 - this is the point of the test
            return "swallowed"
        return "passed"

    with armed("guarded"):
        with pytest.raises(SimulatedCrash):
            guarded()


def test_times_and_disarm_on_exit():
    with armed("twice", times=2):
        for _ in range(2):
            with pytest.raises(SimulatedCrash):
                crashpoint("twice")
        crashpoint("twice")
    with armed("left_armed", times=3):
        pass
    crashpoint("left_armed")


def test_only_the_armed_name_crashes():
    with armed("target"):
        crashpoint("other")
        with pytest.raises(SimulatedCrash):
            crashpoint("target")


def test_concurrent_hits_crash_exactly_times():
    crashes = []

    def worker():
        try:
            crashpoint("shared")
        except SimulatedCrash:
            crashes.append(1)

    with armed("shared", times=3):
        threads = [threading.Thread(target=worker) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert len(crashes) == 3


def test_invalid_times_rejected():
    with pytest.raises(ValueError):
        with armed("x", times=0):
            pass


def test_register_records_names(monkeypatch):
    # A private copy: the global registry is what the crash-everywhere tests enumerate.
    monkeypatch.setattr(crashpoints, "KNOWN_CRASHPOINTS", set(crashpoints.KNOWN_CRASHPOINTS))
    crashpoints.register("registered_example")
    assert "registered_example" in crashpoints.KNOWN_CRASHPOINTS
