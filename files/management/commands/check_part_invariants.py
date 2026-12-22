"""Check only the Stage 2 ledger rules (INV-PRT-*) against this database.

A shortcut for ``check_invariants`` restricted to the split-upload monitors: same
registry, same runner, same alerts (recorded only with --alert).
"""
from django.core.management.base import BaseCommand, CommandError

from core.invariant_monitors import MONITORS, run_monitors


def part_monitors():
    return sorted(name for name, entry in MONITORS.items()
                  if any(rule.startswith('INV-PRT-') for rule in entry.rules))


class Command(BaseCommand):
    help = 'Run the split-upload invariant monitors; --alert records OperationalAlerts for violations.'

    def add_arguments(self, parser):
        parser.add_argument('--alert', action='store_true', help='Record an operational alert per failing check.')
        parser.add_argument('--check', action='append', choices=part_monitors(), help='Run only this check.')

    def handle(self, *args, **options):
        failing = 0
        for result in run_monitors(options['check'] or part_monitors(), record_alerts=options['alert']):
            failing += bool(result.violations or result.error)
            status = (f'monitor failed ({result.error})' if result.error
                      else f'{result.violations} violation(s)' if result.violations else 'OK')
            self.stdout.write(f"{'/'.join(result.rules)} {result.name}: {status}")
            for violation in result.sample[:10]:
                self.stdout.write(f'    {violation}')
        if failing:
            raise CommandError(f'{failing} check(s) found violations.')
