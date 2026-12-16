from io import StringIO
from unittest import skipUnless
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, override_settings

from core.models import User


@override_settings(
    DEBUG=False,
    SECURE_SSL_REDIRECT=True,
    FEATURE_FLAGS={'signup': False, 'google_login': False},
    UPLOAD_DIRECT_ENABLED=False,
)
class EmptyLaunchTests(TestCase):
    def test_open_registration_and_direct_uploads_fail_preflight(self):
        with self.settings(FEATURE_FLAGS={'signup': True, 'google_login': True}, UPLOAD_DIRECT_ENABLED=True):
            with self.assertRaises(CommandError) as error:
                call_command('check_empty_launch')
        self.assertIn('FEATURE_SIGNUP=False and FEATURE_GOOGLE_LOGIN=False', str(error.exception))
        self.assertIn('UPLOAD_DIRECT_ENABLED=False', str(error.exception))

    @skipUnless(connection.vendor == 'sqlite', 'Requires SQLite')
    def test_local_sqlite_cannot_pass_as_hosted_postgresql(self):
        with self.assertRaisesMessage(CommandError, 'Configure PostgreSQL as the default database.'):
            call_command('check_empty_launch')

    @skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL')
    def test_migrated_empty_database_passes_then_refuses_existing_accounts(self):
        output = StringIO()
        call_command('check_empty_launch', stdout=output)
        self.assertIn('zero user accounts', output.getvalue())

        User.objects.create_user(username='existing-owner')
        with self.assertRaisesMessage(CommandError, 'already contains user accounts'):
            call_command('check_empty_launch')
        self.assertEqual(User.objects.count(), 1)

    @skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL')
    def test_pending_migrations_fail_preflight(self):
        with patch('core.management.commands.check_empty_launch.MigrationExecutor.migration_plan',
                   return_value=[('pending', False)]):
            with self.assertRaisesMessage(CommandError, 'Apply the pending migrations'):
                call_command('check_empty_launch')
