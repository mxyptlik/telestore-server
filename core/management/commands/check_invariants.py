"""Check Invariant Ledger rules against real data (read-only apart from alerts).

    python manage.py check_invariants                 # all monitors, record alerts
    python manage.py check_invariants --only staging_orphans --no-alerts
    python manage.py check_invariants --json          # for dashboards / the Control Center
    python manage.py check_invariants --list

Exit status 0 when every monitor passed, 1 when any rule is violated or a monitor
failed to run. Schedule it (cron or Celery beat) every few minutes; violations
become deduplicated OperationalAlerts that the alert task delivers to Telegram.
"""
import json

from django.core.management.base import BaseCommand, CommandError

from core.invariant_monitors import MONITORS, run_monitors


class Command(BaseCommand):
    help = 'Re-check Invariant Ledger rules against the database and staging (read-only).'

    def add_arguments(self, parser):
        parser.add_argument('--only', action='append', default=[], metavar='NAME', help='run only this monitor')
        parser.add_argument('--no-alerts', action='store_true', help='report only; do not record alerts')
        parser.add_argument('--json', action='store_true', help='print results as JSON')
        parser.add_argument('--list', action='store_true', help='list monitors and the rules they check')

    def handle(self, *args, **options):
        if options['list']:
            for name, entry in MONITORS.items():
                self.stdout.write(f"{name} [{', '.join(entry.rules)}]: {entry.doc.splitlines()[0]}")
            return
        unknown = sorted(set(options['only']) - set(MONITORS))
        if unknown:
            raise CommandError(f"Unknown monitor(s): {', '.join(unknown)}")
        results = run_monitors(options['only'] or None, record_alerts=not options['no_alerts'])
        if options['json']:
            self.stdout.write(json.dumps([result.__dict__ for result in results], default=list, indent=2))
        else:
            for result in results:
                if result.error:
                    line = f'ERROR {result.name}: monitor failed ({result.error})'
                elif result.violations:
                    line = (f"FAIL  {result.name} [{', '.join(result.rules)}]: {result.violations} violation(s), "
                            f"e.g. {', '.join(result.sample[:5])}")
                else:
                    line = f"OK    {result.name} [{', '.join(result.rules)}]"
                self.stdout.write(line)
        if any(result.violations or result.error for result in results):
            raise SystemExit(1)
