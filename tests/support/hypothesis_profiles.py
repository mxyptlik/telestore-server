"""Hypothesis profiles for the evaluation tests.

Select with the HYPOTHESIS_PROFILE environment variable:

``ci`` (default)  quick enough for every push: 60 examples, 25 steps per stateful run.
``nightly``       the scheduled deep run: 2,000 examples, 60 steps.
``dev``           10 examples for fast local iteration.

Seeds are derived from the test (``derandomize``) in ``ci`` so a red build can be
reproduced exactly; ``nightly`` explores fresh random seeds every night and prints
a reproduction blob for any failure.
"""
import os

from hypothesis import HealthCheck, settings

_SUPPRESS = [HealthCheck.too_slow, HealthCheck.data_too_large]
settings.register_profile('ci', max_examples=60, derandomize=True, deadline=None, suppress_health_check=_SUPPRESS)
settings.register_profile('nightly', max_examples=2000, deadline=None, suppress_health_check=_SUPPRESS,
                          print_blob=True)
settings.register_profile('dev', max_examples=10, deadline=None, suppress_health_check=_SUPPRESS)

PROFILE = os.environ.get('HYPOTHESIS_PROFILE', 'ci')
STEPS = {'ci': 25, 'nightly': 60, 'dev': 15}.get(PROFILE, 25)


def current():
    return settings.get_profile(PROFILE)
