from django.core.management.base import BaseCommand, CommandError

from core.models import UploadAttempt, UploadJob
from core.telegram_utils import find_message_by_operation_token
from core.upload_execution import UploadExecutionError, confirm_reconciled_attempt


class Command(BaseCommand):
    help = 'Resolve an uncertain upload with an exact receipt from Telegram history.'

    def add_arguments(self, parser):
        parser.add_argument('upload_id', type=int)
        parser.add_argument('--history-limit', type=int, default=100)

    def handle(self, *args, **options):
        upload_id, limit = options['upload_id'], options['history_limit']
        if not 1 <= limit <= 1000:
            raise CommandError('Set --history-limit between 1 and 1000.')
        job = UploadJob.objects.select_related('current_attempt__channel').filter(pk=upload_id).first()
        if not job or job.phase not in {UploadJob.PHASE_RECONCILING, UploadJob.PHASE_REVIEW_REQUIRED}:
            raise CommandError('Upload is not awaiting provider reconciliation.')
        attempt = job.current_attempt
        if not attempt or attempt.outcome != UploadAttempt.OUTCOME_UNKNOWN or not attempt.send_intent_at:
            raise CommandError('The current attempt has no uncertain provider send.')
        if not attempt.channel_id or attempt.channel_id != job.channel_id:
            raise CommandError('The recorded upload channel could not be verified.')

        try:
            receipt = find_message_by_operation_token(attempt.channel.chat_id, str(attempt.operation_id), limit=limit)
        except Exception:
            raise CommandError('Could not read the recorded Telegram channel. Try again when the session is available.') from None
        if receipt is None:
            raise CommandError('Telegram history did not contain one exact matching document. The upload remains on hold.')
        try:
            confirm_reconciled_attempt(attempt.pk, receipt)
        except UploadExecutionError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(self.style.SUCCESS(f'Upload {upload_id} reconciled from Telegram history.'))
