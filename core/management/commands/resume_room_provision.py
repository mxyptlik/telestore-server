from django.core.management.base import BaseCommand, CommandError

from authentication.views import _provision_room


class Command(BaseCommand):
    help = 'Resume an existing pending Telegram storage-room provisioning operation.'

    def handle(self, *args, **options):
        try:
            room = _provision_room(resume_only=True)
        except Exception as exc:
            raise CommandError(f'Provisioning remains pending ({type(exc).__name__}).') from None
        if room is None:
            self.stdout.write('No pending room provision to resume.')
        else:
            self.stdout.write(self.style.SUCCESS(f'Resumed provisioning for room {room.pk}.'))
