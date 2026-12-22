"""Check the Stage 2 ledger rules (INV-PRT-*) against this database."""
from django.core.management.base import BaseCommand, CommandError

from files.parts.monitors import CHECKS, run_checks


class Command(BaseCommand):
    help = 'Run the split-upload reconciler checks; --alert records OperationalAlerts for violations.'

    def add_arguments(self, parser):
        parser.add_argument('--alert', action='store_true', help='Record an operational alert per failing check.')
        parser.add_argument('--check', action='append', choices=sorted(CHECKS), help='Run only this check.')

    def handle(self, *args, **options):
        report = run_checks(alert=options['alert'], only=options['check'])
        failing = 0
        for name, result in report.items():
            count = len(result['violations'])
            failing += bool(count)
            self.stdout.write(f"{result['rule']} {name}: {'OK' if not count else f'{count} violation(s)'}")
            for violation in result['violations'][:10]:
                self.stdout.write(f'    {violation}')
        if failing:
            raise CommandError(f'{failing} check(s) found violations.')
