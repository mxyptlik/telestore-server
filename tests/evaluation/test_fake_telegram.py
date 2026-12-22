"""The fake Telegram provider drives the real upload task, reconciliation and download code."""
import hashlib
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase

from core.models import Bot, StoredFile, TelegramChannel, UploadJob, User
from tests.support.fake_telegram import Duplicate, Fail, FakeTelegram, FloodWait, Lose, Timeout

DATA = b'fake telegram payload ' * 10


class FakeTelegramUploadTests(TestCase):
    def setUp(self):
        cache.clear()
        staging = TemporaryDirectory()
        self.addCleanup(staging.cleanup)
        config = self.settings(UPLOAD_STAGING_DIR=staging.name, UPLOAD_RETRY_JITTER_RATIO=0)
        config.enable()
        self.addCleanup(config.disable)
        heartbeat = patch('core.tasks.start_attempt_heartbeat', return_value=None)
        heartbeat.start()
        self.addCleanup(heartbeat.stop)
        # Jobs are dispatched explicitly by the test, not by the eager broker.
        publisher = patch('files.views.publish_outbox_entry', return_value=None)
        publisher.start()
        self.addCleanup(publisher.stop)
        self.user = User.objects.create_user(username='fake-telegram-owner', password='pw')
        self.channel = TelegramChannel.objects.create(name='fake', chat_id='-1001234')
        Bot.objects.create(name='fake-bot', username='fake_bot', token='fake:token')

    def upload(self, data=DATA):
        from files.views import create_upload_job
        job, _task = create_upload_job(uploaded_file=SimpleUploadedFile('notes.txt', data), user=self.user,
                                       api_key=None, channel=self.channel, mime_type='text/plain')
        return job

    def run_task(self, job):
        from core.tasks import upload_bot_file_task
        try:
            return upload_bot_file_task.run(job.pk)
        except BaseException as exc:  # noqa: BLE001 - the task re-raises after recording state
            return exc

    @pytest.mark.invariant('INV-UPL-003')
    def test_successful_send_links_one_stored_file_to_one_message(self):
        with FakeTelegram() as telegram:
            job = self.upload()
            self.run_task(job)
        job.refresh_from_db()
        self.assertEqual((job.status, job.phase), (UploadJob.STATUS_SUCCESS, UploadJob.PHASE_COMPLETED))
        message = telegram.message(self.channel.chat_id, job.stored_file.message_id)
        self.assertEqual(message.data, DATA)
        self.assertEqual(job.stored_file.size_bytes, len(DATA))
        self.assertEqual(len(telegram.messages_for_operation(job.current_attempt.operation_id)), 1)

    def assert_confirmed_failure_without_message(self, outcome):
        with FakeTelegram() as telegram:
            telegram.script(outcome)
            job = self.upload()
            self.assertIsInstance(self.run_task(job), Exception)
            job.refresh_from_db()
            # The task records send intent before calling the bot pool, so any
            # failure after that is "outcome unknown": it is reconciled, never resent.
            self.assertEqual(job.phase, UploadJob.PHASE_RECONCILING)
            from core.tasks import reconcile_unknown_upload_outcomes
            self.assertEqual(reconcile_unknown_upload_outcomes()['resolved'], 0)
        self.assertFalse(StoredFile.objects.exists())
        self.assertEqual(telegram.live_messages(), [])
        self.assertEqual(len(telegram.sends), 1)

    def test_refusal_after_send_intent_is_reconciled_not_resent(self):
        self.assert_confirmed_failure_without_message(Fail())

    def test_flood_wait_after_send_intent_is_reconciled_not_resent(self):
        self.assert_confirmed_failure_without_message(FloodWait(30))

    @pytest.mark.invariant('INV-UPL-002')
    def test_lost_reply_after_delivery_is_reconciled_to_exactly_one_file(self):
        from core.tasks import reconcile_unknown_upload_outcomes
        with FakeTelegram() as telegram:
            telegram.script(Timeout(delivered=True))
            job = self.upload()
            self.assertIsInstance(self.run_task(job), Exception)
            job.refresh_from_db()
            self.assertEqual(job.phase, UploadJob.PHASE_RECONCILING)
            self.assertEqual(reconcile_unknown_upload_outcomes()['resolved'], 1)
            self.assertEqual(reconcile_unknown_upload_outcomes()['resolved'], 0)
        job.refresh_from_db()
        self.assertEqual(job.phase, UploadJob.PHASE_COMPLETED)
        self.assertEqual(StoredFile.objects.count(), 1)
        self.assertEqual(len(telegram.sends), 1)  # reconciled, never resent

    @pytest.mark.invariant('INV-UPL-002')
    def test_duplicate_delivery_is_never_guessed_and_waits_for_review(self):
        from core.tasks import reconcile_unknown_upload_outcomes
        with FakeTelegram() as telegram:
            telegram.script(Duplicate())
            job = self.upload()
            self.run_task(job)
            job.refresh_from_db()
            # The first copy's receipt came back, so the job completes with that one.
            self.assertEqual(job.phase, UploadJob.PHASE_COMPLETED)
            self.assertEqual(len(telegram.messages_for_operation(job.current_attempt.operation_id)), 2)
            # An ambiguous marker is not resolved automatically.
            self.assertIsNone(telegram.find_message_by_operation_token(
                self.channel.chat_id, job.current_attempt.operation_id))
            self.assertEqual(reconcile_unknown_upload_outcomes()['resolved'], 0)
        self.assertEqual(StoredFile.objects.count(), 1)

    def test_lost_message_is_visible_to_downloads_as_a_storage_error(self):
        with FakeTelegram() as telegram:
            telegram.script(Lose())
            job = self.upload()
            self.run_task(job)
            job.refresh_from_db()
            client = Client()
            client.force_login(self.user)
            response = client.get(f'/files/download/{job.stored_file.file_id}/')
        self.assertEqual(response.status_code, 500)

    def test_download_streams_the_stored_bytes_including_ranges(self):
        with FakeTelegram():
            job = self.upload()
            self.run_task(job)
            job.refresh_from_db()
            client = Client()
            client.force_login(self.user)
            whole = client.get(f'/files/download/{job.stored_file.file_id}/')
            part = client.get(f'/files/download/{job.stored_file.file_id}/', HTTP_RANGE='bytes=5-9')
            self.assertEqual(b''.join(whole.streaming_content), DATA)
            self.assertEqual((part.status_code, b''.join(part.streaming_content)), (206, DATA[5:10]))
        self.assertEqual(whole['ETag'], f'"sha256-{hashlib.sha256(DATA).hexdigest()}"')


def test_seeded_faults_are_reproducible_and_scripts_take_priority():
    def draw(seed):
        telegram = FakeTelegram(seed=seed, fault_rate=0.5)
        return [telegram._next_outcome() for _ in range(40)]

    assert draw(3) == draw(3)
    assert draw(3) != draw(4)
    assert {type(item).__name__ for item in draw(3)} > {'str'}
    telegram = FakeTelegram(seed=1, fault_rate=1.0).script('ok', Lose())
    assert telegram._next_outcome() == 'ok' and telegram._next_outcome() == Lose()
    with pytest.raises(TypeError):
        telegram.script('explode')
    with pytest.raises(ValueError):
        FakeTelegram(fault_rate=2)


def test_patches_are_removed_on_exit():
    import core.tasks
    import core.telegram_utils
    original = core.telegram_utils.upload_file_to_telegram
    with FakeTelegram() as telegram:
        assert core.telegram_utils.upload_file_to_telegram == telegram.upload_file_to_telegram
        assert core.tasks.upload_file_via_owned_session_async == telegram.upload_file_via_owned_session_async
    assert core.telegram_utils.upload_file_to_telegram is original
