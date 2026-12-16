"""Operator recovery operations default to a dry run."""
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from core.models import StoredFile, User, BackupRun, FileReplica, TelegramChannel
from core import recovery


class Command(BaseCommand):
    help = 'Inspect, backup, restore, purge or reconcile files; mutations require --execute.'

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['inspect', 'backup', 'restore', 'purge', 'reconcile', 'unlock', 'abandon-run'])
        scope = parser.add_mutually_exclusive_group()
        scope.add_argument('--file-id')
        scope.add_argument('--user-id', type=int)
        scope.add_argument('--channel-id', type=int, help='Database channel ID, not Telegram chat ID')
        scope.add_argument('--all', action='store_true')
        parser.add_argument('--execute', action='store_true')
        parser.add_argument('--actor-id', type=int, help='Active staff user required for restore/reconcile/unlock')
        parser.add_argument('--replica-id', type=int)
        parser.add_argument('--message-id', type=int)
        parser.add_argument('--destination-id', type=int, help='Database ID of the restore target channel')
        parser.add_argument('--expected-token', help='Exact operation token from inspect; stopped worker required')
        parser.add_argument('--reason', default='')
        parser.add_argument('--run-id')

    def handle(self, *args, **options):
        action = options['action']
        if action == 'abandon-run':
            if not options['run_id']:
                raise CommandError('Specify --run-id.')
            run = BackupRun.objects.get(pk=options['run_id'])
            self.stdout.write(f'Run {run.pk}: {run.status}')
            if not options['execute']:
                return
            actor = User.objects.filter(pk=options['actor_id'], is_staff=True, is_active=True).first()
            if not actor or not options['reason']:
                raise CommandError('Active staff --actor-id and --reason required; stop the worker first.')
            from django.db import transaction
            with transaction.atomic():
                changed = BackupRun.objects.filter(pk=run.pk, status__in=['pending', 'processing']).update(
                    status='failed', finished_at=timezone.now(), error='Abandoned by administrator after worker inspection.')
                if not changed:
                    raise CommandError('Run is already terminal.')
                recovery.event(None, 'run_abandoned', actor.pk, run, reason=options['reason'])
            return
        if action == 'backup':
            if not any(options[k] for k in ('file_id', 'user_id', 'channel_id', 'all')):
                raise CommandError('Select a backup scope or --all.')
            if options['execute']:
                run = BackupRun.objects.create(scope={key: options[key] for key in
                    ('file_id', 'user_id', 'channel_id') if options[key] is not None})
                recovery.execute_run(run.pk)
                run.refresh_from_db()
                self.stdout.write(f'Run {run.pk}: {run.status}')
                if run.status != 'success':
                    raise CommandError('Backup did not fully succeed; inspect the run audit.')
            else:
                candidates = StoredFile.objects.all()
                for key, field in [('file_id', 'file_id'), ('user_id', 'uploader_id'), ('channel_id', 'channel_id')]:
                    if options[key] is not None:
                        candidates = candidates.filter(**{field: options[key]})
                self.stdout.write(f'Would evaluate {candidates.count()} active files.')
            return
        if not any(options[k] for k in ('file_id', 'user_id', 'channel_id', 'all')):
            raise CommandError('Select --file-id, --user-id, --channel-id or --all.')
        files = StoredFile.all_objects.all()
        for option, field in [('file_id', 'file_id'), ('user_id', 'uploader_id'), ('channel_id', 'channel_id')]:
            if options[option] is not None:
                files = files.filter(**{field: options[option]})
        if action == 'purge':
            files = files.filter(deleted_at__isnull=False, purged_at__isnull=True,
                                 recoverable_until__lte=timezone.now())
        actor = None
        if action in ('restore', 'reconcile', 'unlock') and options['execute']:
            actor = User.objects.filter(pk=options['actor_id'], is_active=True, is_staff=True).first()
            if actor is None:
                raise CommandError('Specify an active staff --actor-id.')
        failures = 0
        for file in files.iterator():
            self.stdout.write(f'{file.file_id}: deleted={file.deleted_at} purged={file.purged_at} operation={file.operation_token}')
            if not options['execute'] or action == 'inspect':
                continue
            try:
                if action == 'restore':
                    destination = None
                    if options['destination_id']:
                        destination = TelegramChannel.objects.get(pk=options['destination_id'])
                    recovery.restore(file.pk, actor, destination)
                elif action == 'purge':
                    recovery.purge(file.pk)
                elif action == 'unlock':
                    if not options['file_id'] or not options['expected_token'] or not options['reason']:
                        raise CommandError('Unlock requires a single file, --expected-token and --reason after stopping its worker.')
                    from django.db import transaction
                    with transaction.atomic():
                        changed = StoredFile.all_objects.filter(pk=file.pk, operation_token=options['expected_token']).update(
                            operation_token='', operation_started_at=None)
                        if not changed:
                            raise CommandError('Operation token changed; unlock rejected.')
                        recovery.event(file, 'operator_unlock', actor.pk, reason=options['reason'])
                elif action == 'reconcile':
                    if not options['file_id'] or not options['reason']:
                        raise CommandError('Reconcile requires a single file and --reason.')
                    with recovery.exclusive(file.pk):
                        replica = FileReplica.objects.select_related('channel').get(pk=options['replica_id'], file=file)
                        candidate = options['message_id'] or replica.message_id
                        recovery.verified(replica.channel, candidate, file)
                        replica.message_id = candidate
                        replica.status = 'verified'
                        replica.verified_at = timezone.now()
                        replica.error = ''
                        replica.save()
                        recovery.event(file, 'operator_reconciled', actor.pk, replica_id=replica.pk, reason=options['reason'])
            except Exception as exc:
                failures += 1
                self.stderr.write(f'{file.file_id}: {type(exc).__name__}; inspect audit and provider state.')
        if failures:
            raise CommandError(f'{failures} operation(s) failed; successful operations remain recorded.')
