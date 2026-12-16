from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class EmailPreflightTests(TransactionTestCase):
    def test_fresh_database_without_user_table_skips_the_account_query(self):
        output = StringIO()
        with patch.object(connection.introspection, 'table_names', return_value=[]):
            with patch('core.management.commands.check_account_emails.User.objects.using') as accounts:
                call_command('check_account_emails', stdout=output)
        self.assertIn('user table does not exist yet', output.getvalue())
        accounts.assert_not_called()

    def test_reports_account_ids_on_pre_migration_schema_without_changing_accounts(self):
        executor = MigrationExecutor(connection)
        original_targets = executor.loader.graph.leaf_nodes()
        previous_targets = [('core', '0019_register_room_backup_destinations')]
        executor.migrate(previous_targets)
        historical_apps = executor.loader.project_state(previous_targets).apps
        users = historical_apps.get_model('core', 'User').objects
        try:
            clean_output = StringIO()
            call_command('check_account_emails', stdout=clean_output)
            self.assertIn('No normalized account email collisions', clean_output.getvalue())

            first = users.create(username='first', email='Member@example.test')
            second = users.create(username='second', email=' member@example.test ')
            users.create(username='blank-one')
            users.create(username='blank-two')
            before = list(users.order_by('pk').values_list('pk', 'email'))

            errors = StringIO()
            with self.assertRaisesMessage(CommandError, 'Found 1 email collision group'):
                call_command('check_account_emails', stderr=errors)
            self.assertIn(f'{first.pk}, {second.pk}', errors.getvalue())
            self.assertNotIn('example.test', errors.getvalue())
            self.assertEqual(list(users.order_by('pk').values_list('pk', 'email')), before)

            with self.assertRaisesMessage(RuntimeError, 'Resolve duplicate normalized account emails'):
                MigrationExecutor(connection).migrate(original_targets)
        finally:
            users.filter(username__in=['first', 'second', 'blank-one', 'blank-two']).delete()
            MigrationExecutor(connection).migrate(original_targets)
