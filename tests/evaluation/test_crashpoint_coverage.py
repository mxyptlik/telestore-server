"""Across all stages: every crashpoint in production code is exercised by a fault test.

Fault tests declare the points they die at with ``@exercises_crashpoints(...)``,
which also fails the test if it did not really crash there. So the three sets
compared here are: the calls in the source, the registry, and the points at which
collected tests are known to crash.
"""
import importlib
import inspect
from pathlib import Path

from tests.support.faults import known_crashpoints, production_crashpoint_calls

ROOT = Path(__file__).resolve().parents[2]


def fault_tests():
    """{crashpoint: {test, ...}} from every test module that uses the decorator."""
    exercised = {}
    for path in sorted((ROOT / 'tests').rglob('test_*.py')):
        if path == Path(__file__).resolve() or '@exercises_crashpoints(' not in path.read_text(encoding='utf-8'):
            continue
        module = importlib.import_module('.'.join(path.relative_to(ROOT).with_suffix('').parts))
        owners = [module] + [item for _, item in inspect.getmembers(module, inspect.isclass)
                             if item.__module__ == module.__name__]
        for owner in owners:
            for name, item in vars(owner).items():
                # Only names pytest collects count.
                if name.startswith('test') and callable(item):
                    for point in getattr(item, 'crash_points', ()):
                        exercised.setdefault(point, set()).add(f'{module.__name__}.{name}')
    return exercised


def test_every_crashpoint_call_is_registered_and_every_registered_name_is_called():
    assert sorted(production_crashpoint_calls()) == known_crashpoints()


def test_every_registered_crashpoint_is_exercised_by_a_fault_test():
    exercised = fault_tests()
    missing = [point for point in known_crashpoints() if point not in exercised]
    assert not missing, f'no fault test crashes at: {missing}'
    unknown = sorted(set(exercised) - set(known_crashpoints()))
    assert not unknown, f'fault tests name crashpoints that do not exist: {unknown}'
