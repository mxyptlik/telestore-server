from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor

from core.features import enabled
from core.models import User


class Command(BaseCommand):
    help = 'Verify the initial hosted deployment has a migrated, empty PostgreSQL database and closed registration.'

    def handle(self, *args, **options):
        problems = []
        if connection.vendor != 'postgresql':
            problems.append('Configure PostgreSQL as the default database.')
        if settings.DEBUG or not settings.SECURE_SSL_REDIRECT:
            problems.append('Set DEBUG=False and SECURE_SSL_REDIRECT=True.')
        if enabled('signup') or enabled('google_login'):
            problems.append('Set FEATURE_SIGNUP=False and FEATURE_GOOGLE_LOGIN=False.')
        if settings.UPLOAD_DIRECT_ENABLED:
            problems.append('Set UPLOAD_DIRECT_ENABLED=False.')
        if problems:
            raise CommandError('\n'.join(problems))

        try:
            executor = MigrationExecutor(connection)
            if executor.migration_plan(executor.loader.graph.leaf_nodes()):
                raise CommandError('Apply the pending migrations before checking the empty launch.')
            if User.objects.exists():
                raise CommandError('The launch database already contains user accounts.')
        except DatabaseError:
            raise CommandError('Could not verify the launch database. Check its connection and migration status.') from None
        self.stdout.write(self.style.SUCCESS('Migrated PostgreSQL verified with zero user accounts and closed registration.'))
