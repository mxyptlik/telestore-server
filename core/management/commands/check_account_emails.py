from itertools import groupby
from operator import itemgetter

from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS, connections
from django.db.models import Count, Subquery
from django.db.models.functions import Lower, Trim

from core.models import User


class Command(BaseCommand):
    help = 'Check for email collisions before migrating. Prints account IDs only.'

    def add_arguments(self, parser):
        parser.add_argument('--database', choices=tuple(connections), default=DEFAULT_DB_ALIAS)

    def handle(self, *args, **options):
        database = connections[options['database']]
        if User._meta.db_table not in database.introspection.table_names():
            self.stdout.write('The user table does not exist yet. There are no existing accounts to check.')
            return
        accounts = (
            User.objects.using(options['database'])
            .exclude(email__regex=r'^\s*$')
            .annotate(normalized=Lower(Trim('email')))
        )
        duplicates = (
            accounts.order_by().values('normalized')
            .annotate(account_count=Count('pk'))
            .filter(account_count__gt=1)
            .values('normalized')
        )
        rows = (
            accounts.filter(normalized__in=Subquery(duplicates))
            .order_by('normalized', 'pk')
            .values_list('normalized', 'pk')
        )
        groups = 0
        for groups, (_, members) in enumerate(groupby(rows.iterator(), key=itemgetter(0)), start=1):
            ids = ', '.join(str(account_id) for _, account_id in members)
            self.stderr.write(f'Collision {groups} account IDs: {ids}')
        if groups:
            raise CommandError(f'Found {groups} email collision group(s). Review account ownership before migrating.')
        self.stdout.write('No normalized account email collisions found.')
