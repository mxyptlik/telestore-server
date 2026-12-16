from datetime import timedelta
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from operations.models import RequestMinute, CollectionCoverage


class Command(BaseCommand):
    help = 'Prune request-minute sensors only; preserve durable completion history. Schedule daily.'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=90)

    def handle(self, *args, **options):
        days = options['days']
        if not 7 <= days <= 365:
            raise CommandError('days must be between 7 and 365')
        cutoff = timezone.now() - timedelta(days=days)
        with transaction.atomic():
            count, _ = RequestMinute.objects.filter(minute__lt=cutoff).delete()
            coverage = CollectionCoverage.objects.filter(name='requests').first()
            if coverage and coverage.started_at < cutoff:
                coverage.started_at = cutoff
                coverage.save(update_fields=['started_at'])
        self.stdout.write(f'Removed {count} request buckets older than {days} days.')
