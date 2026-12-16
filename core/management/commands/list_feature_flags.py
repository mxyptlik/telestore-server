from django.core.management.base import BaseCommand
from core.features import FEATURES, enabled


class Command(BaseCommand):
    help = 'List effective global feature flags without exposing secrets.'

    def handle(self, *args, **options):
        for name, feature in sorted(FEATURES.items()):
            self.stdout.write(f'FEATURE_{name.upper()}={enabled(name)}: {feature.description}')
