"""Each pipeline action on its own: recovery, the delete guard, finishing and cleaning up.

The state machine and the crash tests drive these actions through long runs.
These tests pin the exact row each one leaves behind, so a small change to a
condition or a field is noticed at once.
"""
import hashlib
import os
import random
import threading
import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import (
    FileReplica, PartOrphan, PartReplica, ResumableUpload, StoredFile, StoredFilePart, TelegramChannel,
)
from files.parts import pipeline
from files.parts.transport import PartFloodWait, PartOutcomeUnknown, operation_marker
from tests.files.parts_support import CHUNK, PART, SplitFixture

DATA = random.Random(41).randbytes(2 * PART + 9)
LONG_AGO = timezone.now() - timedelta(days=3)
SCHEDULERS = {'files.tasks.pump_split_upload_task': pipeline.schedule_pump,        # SplitFixture replaces both
              'files.tasks.transfer_part_task': pipeline.schedule_transfer}


class PipelineFixture(SplitFixture):
    part_window = 3

    def setUp(self):
        super().setUp()
        self.other_channel = TelegramChannel.objects.create(name='other', chat_id='-100556')

    def receive(self, data=DATA):
        """Every byte received and every part staged; nothing sent yet."""
        self.upload_id = self.create(data).json()['upload_id']
        for offset in range(0, len(data), CHUNK):
            response = self.chunk(self.upload_id, offset, data[offset:offset + CHUNK])
            self.assertEqual(response.status_code, 200, response.content)
        pipeline.pump(self.upload_id, self.telegram, dispatch=False)
        self.part = self.part_at(0)
        self.assertEqual(self.part.state, 'staged')
        return self.upload_id

    def row(self):
        return ResumableUpload.objects.select_related('channel').get(pk=self.upload_id)

    def part_at(self, index):
        return StoredFilePart.objects.get(upload_id=self.upload_id, index=index)

    def change_upload(self, **values):
        ResumableUpload.objects.filter(pk=self.upload_id).update(**values)

    def change_part(self, **values):
        StoredFilePart.objects.filter(pk=self.part.pk).update(**values)

    def values(self, *names):
        return StoredFilePart.objects.values_list(*names).get(pk=self.part.pk)

    def orphans(self):
        return sorted(PartOrphan.objects.values_list('channel_id', 'message_id', 'reason', 'part_id'))

    def publish(self, data=None, token=None, channel=None):
        """A message carrying the part's token, as an earlier send would leave it."""
        data = DATA[:PART] if data is None else data
        return self.telegram._publish((channel or self.channel).chat_id, data,
                                      operation_marker(token or self.part.operation_token))

    def lookup_fails(self):
        return patch.object(self.telegram, 'find', side_effect=RuntimeError('no connection'))


@pytest.mark.invariant('INV-PRT-007')
class RecoverPartTests(PipelineFixture, TestCase):
    """A send whose answer never came: look for the message before sending again."""

    def setUp(self):
        super().setUp()
        self.receive()
        self.change_part(state='transferring', lease_token=None, lease_expires_at=LONG_AGO, attempts=1,
                         next_eligible_at=LONG_AGO, last_error='before', updated_at=LONG_AGO)

    def recover(self):
        return pipeline.recover_part(self.part.pk, self.telegram)

    def test_only_a_transfer_without_an_owner_is_recovered(self):
        message = self.publish()
        for state, lease in (('staged', None), ('stored', None), ('transferring', uuid.uuid4())):
            self.change_part(state=state, lease_token=lease)
            self.assertEqual(self.recover(), 'skipped')
            self.assertEqual(self.values('state', 'lease_token', 'message_id'), (state, lease, None))
        self.assertEqual(pipeline.recover_part(10 ** 9, self.telegram), 'skipped')
        self.assertEqual((self.telegram.message_ids(), self.orphans()), ([message], []))

    def test_the_lost_message_is_adopted(self):
        message = self.publish()
        self.publish(channel=self.other_channel)                     # not where this upload stores its parts
        self.publish(token=uuid.uuid4())                              # another part's message
        self.assertEqual(self.recover(), 'stored')
        part = StoredFilePart.objects.get(pk=self.part.pk)
        self.assertEqual((part.state, part.channel_id, part.message_id), ('stored', self.channel.pk, message))
        self.assertEqual((part.telegram_file_id, part.telegram_document_id), (f'doc{message}', f'doc{message}'))
        self.assertEqual((part.lease_token, part.lease_expires_at, part.next_eligible_at, part.last_error),
                         (None, None, None, ''))
        for moment in (part.stored_at, part.updated_at):
            self.assertLess(abs((timezone.now() - moment).total_seconds()), 60)
        self.assertEqual(self.orphans(), [])

    def test_of_several_copies_one_is_kept_and_the_rest_are_queued(self):
        messages = [self.publish() for _ in range(3)]
        with patch.object(self.telegram, 'find', return_value=list(reversed(self.telegram.find(
                self.channel.chat_id, self.part.operation_token)))):
            self.assertEqual(self.recover(), 'stored')
        self.assertEqual(self.values('message_id'), (messages[0],))      # the oldest, in any search order
        self.assertEqual(self.orphans(), [(self.channel.pk, message, 'duplicate_send', self.part.pk)
                                          for message in messages[1:]])

    def test_a_message_of_another_size_is_queued_never_adopted(self):
        short, good = self.publish(DATA[:PART - 1]), self.publish()
        self.assertEqual(self.recover(), 'stored')
        self.assertEqual(self.values('message_id'), (good,))
        self.assertEqual(self.orphans(), [(self.channel.pk, short, 'size_mismatch', self.part.pk)])

    def test_when_nothing_was_published_the_part_can_be_sent_again(self):
        short = self.publish(DATA[:PART - 1])
        self.assertEqual(self.recover(), 'staged')
        self.assertEqual(self.values('state', 'message_id', 'lease_token', 'lease_expires_at', 'next_eligible_at',
                                     'last_error'), ('staged', None, None, None, None, 'telegram_outcome_unknown'))
        self.assertGreater(self.values('updated_at')[0], LONG_AGO)
        self.assertEqual(self.orphans(), [(self.channel.pk, short, 'size_mismatch', self.part.pk)])

    def test_a_failed_lookup_decides_nothing(self):
        self.publish()
        with self.lookup_fails(), self.assertLogs('files.parts.pipeline', 'WARNING') as logs:
            self.assertEqual(self.recover(), 'lookup_failed')
        self.assertEqual(logs.records[0].getMessage(),
                         f'Part recovery lookup failed part={self.part.pk}; will retry.')
        self.assertEqual(self.values('state', 'updated_at', 'last_error'), ('transferring', LONG_AGO, 'before'))

    @pytest.mark.invariant('INV-PRT-004')
    def test_a_message_waiting_for_deletion_is_never_adopted(self):
        queued, deleting, free = self.publish(), self.publish(), self.publish()
        pipeline.queue_orphan(self.channel.pk, queued, 'lease_lost', self.part)
        PartOrphan.objects.create(channel=self.channel, message_id=deleting, reason='x', resolution='deleting')
        PartOrphan.objects.create(channel=self.other_channel, message_id=free, reason='x')   # same number, elsewhere
        self.assertEqual(self.recover(), 'stored')
        self.assertEqual(self.values('message_id'), (free,))

    @pytest.mark.invariant('INV-PRT-004')
    def test_a_message_kept_because_it_was_in_use_may_be_adopted(self):
        message = self.publish()
        PartOrphan.objects.create(channel=self.channel, message_id=message, reason='x', resolution='referenced')
        self.assertEqual(self.recover(), 'stored')
        self.assertEqual(self.values('message_id'), (message,))

    def test_a_part_that_moved_on_during_the_lookup_is_left_alone(self):
        message, found = self.publish(), self.telegram.find

        def another_worker_recovers_first(*args, **kwargs):
            result = found(*args, **kwargs)
            self.change_part(state='stored', message_id=77, channel=self.channel)
            return result
        with patch.object(self.telegram, 'find', side_effect=another_worker_recovers_first):
            self.assertEqual(self.recover(), 'skipped')
        self.assertEqual(self.values('state', 'message_id'), ('stored', 77))
        self.assertIn(message, self.telegram.message_ids())

    @pytest.mark.invariant('INV-PRT-004')
    def test_messages_of_an_ended_upload_are_queued(self):
        for status in ('expired', 'failed', 'completed'):
            PartOrphan.objects.all().delete()
            self.change_part(state='transferring', updated_at=LONG_AGO)
            self.change_upload(status=status)
            messages = [self.publish(), self.publish(DATA[:3])]
            self.assertEqual(self.recover(), 'abandoned')
            self.assertEqual(self.values('state', 'message_id'), ('staged', None))
            self.assertGreater(self.values('updated_at')[0], LONG_AGO)
            self.assertEqual(self.orphans(), [(self.channel.pk, message, 'abandoned_upload', self.part.pk)
                                              for message in sorted(messages)])
            for message in messages:
                self.telegram.lose(self.channel.chat_id, message)


@pytest.mark.invariant('INV-PRT-004')
class MessageReferenceTests(PipelineFixture, TestCase):
    """The question asked before every deletion: does anything still use this message?"""

    MESSAGE = 500

    def setUp(self):
        super().setUp()
        self.file = self.stored_file()

    def stored_file(self, **values):
        stored = StoredFile(file_id=f'tsp_{uuid.uuid4().hex}', message_id=None, original_filename='f', size_bytes=3,
                            uploader=self.user, channel=self.channel, is_large_file=True, **values)
        stored._split_parts = True
        stored.save()
        return stored

    def part_row(self, **values):
        values = {'file': self.file, 'channel': self.channel, 'message_id': self.MESSAGE, **values}
        return StoredFilePart.objects.create(index=0, offset=0, size=3, state='stored', **values)

    def uses(self, channel=None, message=None, **options):
        return pipeline.message_references((channel or self.channel).pk, message or self.MESSAGE, **options)

    def assert_found(self, name, owner=None):
        """Found, tied to this channel and number, and ignored only for the file that asks."""
        owner = owner or self.file
        self.assertEqual(self.uses(), [name])
        self.assertEqual(self.uses(channel=self.other_channel), [])
        self.assertEqual(self.uses(message=self.MESSAGE + 1), [])
        self.assertEqual(self.uses(excluding_file=owner.pk), [])
        self.assertEqual(self.uses(excluding_file=self.stored_file().pk), [name])
        StoredFile.all_objects.filter(pk=owner.pk).update(deleted_at=timezone.now())
        self.assertEqual(self.uses(), [name], 'a file in the trash can still be restored')
        StoredFile.all_objects.filter(pk=owner.pk).update(purged_at=timezone.now())
        self.assertEqual(self.uses(), [])

    def test_nothing_uses_an_unknown_message(self):
        self.assertEqual(self.uses(), [])

    def test_a_part_of_a_file(self):
        self.part_row()
        self.assert_found('part')

    def test_a_part_of_a_running_upload(self):
        self.upload_id = self.create(DATA).json()['upload_id']
        StoredFilePart.objects.filter(upload_id=self.upload_id, index=1).update(
            state='stored', channel=self.channel, message_id=self.MESSAGE)
        for status, expected in (('receiving', ['part']), ('finalizing', ['part']), ('expired', []), ('failed', [])):
            self.change_upload(status=status)
            self.assertEqual(self.uses(), expected, status)

    def replica_rows(self):
        part = self.part_row(channel=self.other_channel, message_id=1)
        umbrella = FileReplica.objects.create(file=self.file, channel=self.channel, message_id=None)
        return PartReplica.objects.create(part=part, file_replica=umbrella, channel=self.channel,
                                          message_id=self.MESSAGE, status='verified')

    def test_a_backup_copy_of_a_part(self):
        copy = self.replica_rows()
        for status, expected in (('pending', ['part_replica']), ('deleting', []), ('deleted', []),
                                 ('verified', ['part_replica'])):
            PartReplica.objects.filter(pk=copy.pk).update(status=status)
            self.assertEqual(self.uses(), expected, status)
        self.assert_found('part_replica')

    def test_a_backup_copy_of_a_file(self):
        copy = FileReplica.objects.create(file=self.file, channel=self.channel, message_id=self.MESSAGE)
        for status, expected in (('verified', ['replica']), ('deleting', []), ('deleted', []),
                                 ('pending', ['replica'])):
            FileReplica.objects.filter(pk=copy.pk).update(status=status)
            self.assertEqual(self.uses(), expected, status)
        self.assert_found('replica')

    def test_a_file_stored_in_one_message(self):
        StoredFile.all_objects.filter(pk=self.file.pk).update(message_id=self.MESSAGE)
        self.assert_found('file')

    def test_an_old_style_backup(self):
        StoredFile.all_objects.filter(pk=self.file.pk).update(backup_channel=self.channel,
                                                              backup_message_id=self.MESSAGE)
        self.assert_found('legacy_backup')

    def test_every_user_is_listed(self):
        self.replica_rows()
        StoredFilePart.objects.update(channel=self.channel, message_id=self.MESSAGE)
        StoredFile.all_objects.filter(pk=self.file.pk).update(
            message_id=self.MESSAGE, backup_channel=self.channel, backup_message_id=self.MESSAGE)
        FileReplica.objects.update(message_id=self.MESSAGE)
        self.assertEqual(self.uses(), ['part', 'part_replica', 'file', 'legacy_backup', 'replica'])


@pytest.mark.invariant('INV-PRT-004')
class OrphanQueueTests(PipelineFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.message = self.telegram._publish(self.channel.chat_id, b'abc', 'x')

    def queue(self, **changes):
        orphan = pipeline.queue_orphan(self.channel.pk, self.message, 'lease_lost')
        PartOrphan.objects.filter(pk=orphan.pk).update(**changes) if changes else None
        return orphan

    def state(self, orphan):
        orphan.refresh_from_db()
        return orphan.resolution, orphan.resolved_at is not None

    def test_a_message_is_queued_once_and_only_when_it_is_known(self):
        self.assertIsNone(pipeline.queue_orphan(None, 5, 'x'))
        self.assertIsNone(pipeline.queue_orphan(self.channel.pk, None, 'x'))
        first = self.queue()
        self.assertEqual(pipeline.queue_orphan(self.channel.pk, self.message, 'other').pk, first.pk)
        first.refresh_from_db()
        self.assertEqual((first.reason, first.part_id, first.resolution), ('lease_lost', None, ''))

    def test_only_an_entry_that_was_kept_is_queued_again(self):
        orphan = self.queue(resolution='referenced', resolved_at=timezone.now())
        pipeline.queue_orphan(self.channel.pk, self.message, 'purged')
        self.assertEqual((*self.state(orphan), orphan.reason), ('', False, 'purged'))
        PartOrphan.objects.update(resolution='deleted', resolved_at=timezone.now())
        pipeline.queue_orphan(self.channel.pk, self.message, 'again')
        self.assertEqual((*self.state(orphan), orphan.reason), ('deleted', True, 'purged'))

    def test_one_deleter_holds_an_entry_until_its_claim_is_stale(self):
        orphan = self.queue()
        self.assertTrue(pipeline.claim_orphan(orphan.pk))
        self.assertFalse(pipeline.claim_orphan(orphan.pk))
        orphan.refresh_from_db()
        self.assertEqual((orphan.resolution, orphan.attempts), ('deleting', 1))
        self.assertLess((timezone.now() - orphan.claimed_at).total_seconds(), 60)
        for age, claimed in ((590, False), (610, True)):
            PartOrphan.objects.update(claimed_at=timezone.now() - timedelta(seconds=age))
            self.assertEqual(pipeline.claim_orphan(orphan.pk), claimed, age)
        PartOrphan.objects.update(claimed_at=LONG_AGO, resolved_at=LONG_AGO)
        self.assertFalse(pipeline.claim_orphan(orphan.pk))

    def test_a_deleted_message_is_recorded_as_gone(self):
        orphan = self.queue()
        self.assertEqual(pipeline.delete_orphan(orphan.pk, self.telegram), 'deleted')
        self.assertEqual(self.state(orphan), ('deleted', True))
        self.assertEqual(self.telegram.deleted, [(self.channel.chat_id, self.message)])
        self.assertEqual(pipeline.delete_orphan(orphan.pk, self.telegram), 'not_claimed')
        self.assertEqual(len(self.telegram.deleted), 1)

    def test_a_deletion_that_failed_or_did_nothing_is_tried_again(self):
        orphan = self.queue()
        for method, result in (('delete', {'side_effect': RuntimeError}), ('delete', {'return_value': None}),
                               ('inspect', {'side_effect': RuntimeError})):
            with patch.object(self.telegram, method, **result):
                self.assertEqual(pipeline.delete_orphan(orphan.pk, self.telegram), 'retry')
            self.assertEqual(self.state(orphan), ('', False))
        self.assertEqual(pipeline.delete_orphan(orphan.pk, self.telegram), 'deleted')

    def test_a_message_in_use_is_kept_without_asking_telegram(self):
        StoredFile.objects.create(file_id='BQAD-x', message_id=self.message, original_filename='f', size_bytes=3,
                                  uploader=self.user, channel=self.channel, is_large_file=True)
        orphan = self.queue()
        self.assertEqual(pipeline.delete_orphan(orphan.pk, self.telegram), 'referenced')
        self.assertEqual(self.state(orphan), ('referenced', True))
        self.assertEqual((self.telegram.deleted, self.telegram.message_ids()), ([], [self.message]))

    def test_the_sweep_takes_the_oldest_first_up_to_its_limit(self):
        orphans = [pipeline.queue_orphan(self.channel.pk, 900 + index, 'x') for index in range(4)]
        for age, orphan in enumerate(orphans):
            PartOrphan.objects.filter(pk=orphan.pk).update(created_at=timezone.now() - timedelta(hours=age))
        PartOrphan.objects.filter(pk=orphans[3].pk).update(resolution='deleted', resolved_at=timezone.now())
        self.assertEqual(pipeline.delete_orphans(self.telegram, limit=2), {'deleted': 2})
        self.assertEqual([message for _, message in self.telegram.deleted], [902, 901])
        with patch.object(self.telegram, 'delete', side_effect=RuntimeError):
            self.assertEqual(pipeline.delete_orphans(self.telegram), {'retry': 1})


class SendingTests(PipelineFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.receive()

    def transfer(self, outcome='ok'):
        self.telegram.script.append(outcome)
        return pipeline.transfer_part(self.part.pk, self.telegram)

    def wait_left(self):
        return (self.values('next_eligible_at')[0] - timezone.now()).total_seconds()

    @override_settings(UPLOAD_PART_LEASE_SECONDS=300, UPLOAD_PART_MAX_ATTEMPTS=3)
    def test_a_claim_takes_an_eligible_part_for_a_limited_time(self):
        now = timezone.now()
        for refused in ({'state': 'missing'}, {'attempts': 3}, {'next_eligible_at': now + timedelta(seconds=1)}):
            self.change_part(**{'state': 'staged', 'attempts': 2, 'next_eligible_at': None, **refused})
            self.assertIsNone(pipeline.claim_part(self.part.pk, now=now), refused)
        self.change_part(state='staged', attempts=2, next_eligible_at=now, updated_at=LONG_AGO)
        for status in ('expired', 'failed', 'completed'):
            self.change_upload(status=status)
            self.assertIsNone(pipeline.claim_part(self.part.pk, now=now), status)
        self.change_upload(status='finalizing')
        claim = pipeline.claim_part(self.part.pk, now=now)
        self.assertEqual((claim.part_id, claim.attempt), (self.part.pk, 3))
        self.assertEqual(self.values('state', 'lease_token', 'lease_expires_at', 'attempts', 'updated_at'),
                         ('transferring', claim.token, now + timedelta(seconds=300), 3, now))
        self.assertIsNone(pipeline.claim_part(self.part.pk, now=now))

    @override_settings(UPLOAD_RESUMABLE_TTL_SECONDS=5000)
    def test_a_confirmed_send_is_recorded_completely(self):
        self.change_upload(expires_at=timezone.now() + timedelta(seconds=5))
        self.change_part(last_error='before', next_eligible_at=LONG_AGO, updated_at=LONG_AGO)
        with patch.object(self.telegram, 'upload', wraps=self.telegram.upload) as upload:
            self.assertEqual(self.transfer(), 'stored')
        path = pipeline.part_path(self.row(), 0)
        upload.assert_called_once_with(path, 'big.bin.part0001', self.channel.chat_id, self.part.operation_token)
        message, = self.telegram.message_ids()
        self.assertEqual(
            self.values('state', 'channel_id', 'message_id', 'telegram_file_id', 'telegram_document_id',
                        'lease_token', 'lease_expires_at', 'last_error', 'next_eligible_at'),
            ('stored', self.channel.pk, message, f'doc{message}', f'doc{message}', None, None, '', None))
        for moment in self.values('stored_at', 'updated_at'):
            self.assertLess(abs((timezone.now() - moment).total_seconds()), 60)
        left = (self.row().expires_at - timezone.now()).total_seconds()
        self.assertTrue(4900 < left <= 5000, left)              # progress keeps the upload alive
        self.assertEqual(self.transfer(), 'not_claimed')

    @override_settings(UPLOAD_PART_RETRY_MAX_SECONDS=600)
    def test_a_confirmed_failure_waits_longer_each_time(self):
        for attempt, delay in ((1, 5), (2, 10), (3, 20)):
            self.change_part(next_eligible_at=None, updated_at=LONG_AGO)
            self.assertEqual(self.transfer('fail'), 'failed')
            self.assertEqual(self.values('state', 'lease_token', 'lease_expires_at', 'attempts', 'last_error'),
                             ('staged', None, None, attempt, 'telegram_send_failed'))
            self.assertTrue(delay - 5 < self.wait_left() <= delay)
            self.assertGreater(self.values('updated_at')[0], LONG_AGO)

    def test_a_flood_wait_is_obeyed(self):
        self.assertEqual(self.transfer('flood'), 'flood_wait')
        self.assertEqual(self.values('state', 'last_error'), ('staged', 'telegram_flood_wait'))
        self.assertTrue(0 < self.wait_left() <= 3)
        self.change_part(next_eligible_at=None)
        with patch.object(self.telegram, 'upload', side_effect=PartFloodWait(0)):
            self.assertEqual(pipeline.transfer_part(self.part.pk, self.telegram), 'flood_wait')
        self.assertTrue(-5 < self.wait_left() <= 1)

    @pytest.mark.invariant('INV-PRT-007')
    def test_an_unknown_outcome_keeps_the_lease_for_recovery(self):
        self.assertEqual(self.transfer('unknown_sent'), 'unknown')
        state, lease, error = self.values('state', 'lease_token', 'last_error')
        self.assertEqual((state, error), ('transferring', 'telegram_outcome_unknown'))
        self.assertIsNotNone(lease)
        self.assertEqual(self.transfer(), 'not_claimed')
        self.assertEqual(self.telegram.uploads, 1)

    def test_missing_staging_bytes_are_never_sent(self):
        claim = pipeline.claim_part(self.part.pk)
        self.change_part(staging_deleted=True)
        with self.assertRaises(pipeline.StagingGone):
            pipeline.send_part(claim, self.telegram)
        self.change_part(staging_deleted=False, state='staged', lease_token=None)
        os.unlink(pipeline.part_path(self.row(), 0))
        self.assertEqual(self.transfer(), 'staging_gone')
        self.assertEqual(self.telegram.uploads, 0)

    @pytest.mark.invariant('INV-PRT-003')
    def test_a_message_of_the_wrong_size_goes_back_to_the_queue(self):
        self.assertEqual(self.transfer('short'), 'lease_lost')
        message, = self.telegram.message_ids()
        self.assertEqual(self.orphans(), [(self.channel.pk, message, 'size_mismatch', self.part.pk)])
        self.assertEqual(self.values('state', 'message_id', 'last_error'), ('staged', None, 'telegram_size_mismatch'))
        self.assertTrue(0 < self.wait_left() <= 5)

    @pytest.mark.invariant('INV-PRT-004')
    def test_a_worker_that_lost_its_lease_changes_nothing(self):
        claim = pipeline.claim_part(self.part.pk)
        sent = pipeline.send_part(claim, self.telegram)
        self.change_part(lease_token=uuid.uuid4())
        self.assertFalse(pipeline.release_part(claim, delay=1, error='late'))
        self.assertFalse(pipeline.commit_part(claim, sent))
        self.assertEqual(self.values('state', 'message_id', 'last_error'), ('transferring', None, ''))
        self.assertEqual(self.orphans(), [(self.channel.pk, sent.message_id, 'lease_lost', self.part.pk)])

    @pytest.mark.invariant('INV-PRT-004')
    def test_a_late_commit_never_queues_the_message_the_part_uses(self):
        claim = pipeline.claim_part(self.part.pk)
        sent = pipeline.send_part(claim, self.telegram)
        self.change_part(state='stored', lease_token=None, message_id=sent.message_id, channel=self.channel)
        self.assertFalse(pipeline.commit_part(claim, sent))
        self.assertEqual(self.orphans(), [])

    def test_a_lease_ends_only_when_its_time_has_passed(self):
        claim, now = pipeline.claim_part(self.part.pk), timezone.now()
        self.change_part(lease_expires_at=now + timedelta(seconds=1))
        self.assertFalse(pipeline.expire_lease(self.part.pk, now=now))
        self.assertEqual(self.values('lease_token'), (claim.token,))
        self.change_part(lease_expires_at=now)
        self.assertTrue(pipeline.expire_lease(self.part.pk, now=now))
        self.assertEqual(self.values('state', 'lease_token', 'updated_at'), ('transferring', None, now))
        self.assertFalse(pipeline.expire_lease(self.part.pk, now=now))

    @override_settings(UPLOAD_PART_LEASE_SECONDS=300)
    def test_a_slow_send_keeps_renewing_its_own_lease(self):
        claim = pipeline.claim_part(self.part.pk)
        self.change_part(lease_expires_at=LONG_AGO)
        with patch.object(pipeline.connections, 'close_all') as close:
            stopped = ScriptedStop([False, True])
            pipeline._renew_lease(claim, stopped)
            self.assertEqual(stopped.waits, [100, 100])
            left = (self.values('lease_expires_at')[0] - timezone.now()).total_seconds()
            self.assertTrue(200 < left <= 300, left)
            self.change_part(lease_token=uuid.uuid4(), lease_expires_at=LONG_AGO)      # someone else's now
            pipeline._renew_lease(claim, ScriptedStop([False, True]))
            self.assertEqual(self.values('lease_expires_at'), (LONG_AGO,))
            self.assertEqual(close.call_count, 2)

    def test_the_renewer_runs_exactly_as_long_as_the_send(self):
        claim, seen = pipeline.claim_part(self.part.pk), []

        def renew(claimed, stopped):
            seen.append((claimed, stopped.wait(10)))
        for error in (None, PartOutcomeUnknown('timeout')):
            seen.clear()
            transport = type('Slow', (), {'upload': lambda self, *args: self.result(),
                                          'result': lambda self: _give(error)})()
            with patch.object(pipeline, '_renew_lease', side_effect=renew):
                if error is None:
                    self.assertEqual(pipeline.send_part(claim, transport), 'sent')
                else:
                    with self.assertRaises(PartOutcomeUnknown):
                        pipeline.send_part(claim, transport)
            self.assertEqual(seen, [(claim, True)])
            self.assertNotIn(f'part-lease-{claim.part_id}', [thread.name for thread in threading.enumerate()])


def _give(error):
    if error is not None:
        raise error
    return 'sent'


class ScriptedStop:
    """threading.Event whose wait() answers from a list, so no test sleeps."""

    def __init__(self, answers):
        self.answers, self.waits = list(answers), []

    def wait(self, seconds):
        self.waits.append(seconds)
        return self.answers.pop(0)


@pytest.mark.invariant('INV-PRT-001')
class FinalizeTests(PipelineFixture, TestCase):
    def ready(self, data=DATA, **body):
        """All parts stored and hashed, the client has completed, nothing finalized yet."""
        self.receive(data)
        for part in StoredFilePart.objects.filter(upload_id=self.upload_id):
            self.assertEqual(pipeline.transfer_part(part.pk, self.telegram), 'stored')
        self.assertEqual(self.complete(self.upload_id, data).status_code, 202)
        self.assertEqual(self.row().status, 'finalizing')

    def finalize(self):
        return pipeline.finalize(self.upload_id, self.telegram)

    def test_a_multi_part_file_is_described_completely(self):
        self.ready()
        self.change_upload(updated_at=LONG_AGO, received_size_bytes=0)
        folder = self.row().receipt_path
        stored = self.finalize()
        stored.refresh_from_db()
        self.assertRegex(stored.file_id, r'^tsp_[0-9a-f]{32}$')
        self.assertEqual((stored.message_id, stored.telegram_document_id, stored.bot_id), (None, '', None))
        self.assertEqual((stored.original_filename, stored.mime_type, stored.size_bytes, stored.content_sha256),
                         ('big.bin', 'application/octet-stream', len(DATA), hashlib.sha256(DATA).hexdigest()))
        self.assertEqual((stored.uploader_id, stored.api_key_id, stored.channel_id, stored.is_large_file),
                         (self.user.pk, None, self.channel.pk, True))
        self.assertEqual((stored.part_count, stored.part_size), (3, PART))
        self.assertEqual(list(StoredFilePart.objects.filter(file=stored).values_list('index', flat=True)), [0, 1, 2])
        upload = self.row()
        self.assertEqual((upload.status, upload.result_file_id, upload.received_size_bytes, upload.receipt_path),
                         ('completed', stored.pk, len(DATA), ''))
        self.assertGreater(upload.updated_at, LONG_AGO)
        self.assertFalse(os.path.exists(folder))
        self.assertIsNone(self.finalize())                              # once only
        self.assertEqual(StoredFile.objects.count(), 1)

    @pytest.mark.invariant('INV-PRT-008')
    def test_a_one_part_file_looks_like_any_large_file(self):
        self.ready(DATA[:PART])
        message, = self.telegram.message_ids()
        stored = self.finalize()
        self.assertEqual((stored.file_id, stored.message_id, stored.telegram_document_id, stored.part_count),
                         (f'doc{message}', message, f'doc{message}', 1))

    def test_a_one_part_file_without_a_telegram_id_gets_its_own(self):
        self.ready(DATA[:PART])
        self.change_part(telegram_file_id='')
        self.assertRegex(self.finalize().file_id, r'^tsp_[0-9a-f]{32}$')

    def test_nothing_is_finalized_before_everything_is_stored_and_hashed(self):
        self.ready()
        for change, undo in (
                (lambda: self.change_upload(status='receiving'), lambda: self.change_upload(status='finalizing')),
                (lambda: self.change_upload(hash_cursor=2), lambda: self.change_upload(hash_cursor=3)),
                (lambda: self.change_part(state='transferring'), lambda: self.change_part(state='stored')),
                (lambda: self.change_part(upload=None), lambda: self.change_part(upload_id=self.upload_id))):
            change()
            self.assertIsNone(self.finalize())
            self.assertFalse(StoredFile.objects.exists())
            self.assertNotEqual(self.row().status, 'failed')
            undo()
        self.assertIsNone(pipeline.finalize(uuid.uuid4(), self.telegram))
        self.assertIsNotNone(self.finalize())

    def test_a_wrong_or_partial_hash_fails_the_upload(self):
        self.ready()
        state = self.row().hash_state
        for changes, code in (({'expected_sha256': 'f' * 64}, 'checksum_mismatch'),
                              ({'hash_state': {**state, 'n': state['n'] + 64}}, 'hash_incomplete')):
            self.change_upload(status='finalizing', error_code='', hash_state=state, expected_sha256='')
            self.change_upload(**changes)
            with patch('core.alerts.record_operational_alert') as alert:
                self.assertIsNone(self.finalize())
            alert.assert_called_once_with(f'split_upload.{code}', severity='warning',
                                          dedupe_key=f'split_upload:{self.upload_id}')
            self.assertEqual((self.row().status, self.row().error_code), ('failed', code))
        self.assertFalse(StoredFile.objects.exists())

    def test_without_a_client_digest_the_servers_own_is_kept(self):
        self.ready()
        self.change_upload(expected_sha256='')
        self.assertEqual(self.finalize().content_sha256, hashlib.sha256(DATA).hexdigest())

    def test_the_completion_is_counted_once_with_its_source(self):
        from core.models import APIKey
        from operations.models import PlatformEvent
        self.ready()
        self.change_upload(api_key=APIKey.objects.create(user=self.user, key=APIKey.generate_key()))
        stored = self.finalize()
        self.assertEqual(stored.api_key_id, self.row().api_key_id)
        event = PlatformEvent.objects.get(event_type='upload_completed')
        self.assertEqual((event.source, event.bytes, event.account_id, event.dedup_key),
                         ('sdk', len(DATA), self.user.pk, f'upload-success:job:split:{self.upload_id}'))
        self.ready(DATA[:PART + 1])
        self.finalize()
        self.assertEqual(sorted(PlatformEvent.objects.filter(
            event_type='upload_completed').values_list('source', flat=True)), ['sdk', 'web'])

    def test_a_failing_metric_does_not_fail_the_file(self):
        self.ready()
        with patch('operations.events.record_file_completion', side_effect=RuntimeError), \
                self.assertLogs('files.parts.pipeline', 'ERROR') as logs:
            self.assertIsNotNone(self.finalize())
        self.assertEqual(logs.records[0].getMessage(),
                         f'Upload completion metric not recorded upload={self.upload_id}')
        self.assertEqual((self.row().status, self.row().receipt_path), ('completed', ''))

    def test_losing_the_race_leaves_no_second_file(self):
        self.ready()
        tiling = pipeline.check_tiling

        def another_worker_ends_it(*args):
            self.change_upload(status='failed')
            return tiling(*args)
        with patch.object(pipeline, 'check_tiling', side_effect=another_worker_ends_it):
            self.assertIsNone(self.finalize())
        self.assertFalse(StoredFile.all_objects.exists())
        self.assertFalse(StoredFilePart.objects.filter(file__isnull=False).exists())

    @pytest.mark.invariant('INV-PRT-004')
    def test_extra_copies_of_retried_parts_are_queued(self):
        self.ready()
        extra = {index: self.publish(token=self.part_at(index).operation_token) for index in range(3)}
        StoredFilePart.objects.filter(pk=self.part_at(1).pk).update(attempts=2)
        self.assertIsNotNone(self.finalize())
        self.assertEqual(self.orphans(), [(self.channel.pk, extra[1], 'duplicate_send', self.part_at(1).pk)])

    @pytest.mark.invariant('INV-PRT-004')
    def test_a_failed_search_for_copies_is_repeated_by_the_pump(self):
        self.ready()
        StoredFilePart.objects.filter(upload_id=self.upload_id).update(attempts=2)
        copies = [self.publish(token=self.part_at(index).operation_token) for index in (0, 2)]
        find, lost = self.telegram.find, str(self.part.operation_token)

        def first_part_fails(chat_id, token, **options):
            if str(token) == lost:
                raise RuntimeError('no connection')
            return find(chat_id, token, **options)
        with patch.object(self.telegram, 'find', side_effect=first_part_fails):
            self.assertFalse(pipeline.queue_duplicates(self.row(), self.telegram))
        self.assertEqual([row[1] for row in self.orphans()], copies[1:])      # the others were still searched
        with patch.object(pipeline, '_remove_staging_dir'):
            self.assertIsNotNone(self.finalize())
        with self.lookup_fails():
            self.assertEqual(pipeline.pump(self.upload_id, self.telegram), 'completed')
        self.assertNotEqual(self.row().receipt_path, '')
        self.assertEqual(pipeline.pump(self.upload_id, self.telegram), 'completed')
        self.assertEqual(self.row().receipt_path, '')
        self.assertEqual([row[1] for row in self.orphans()], copies)


@pytest.mark.invariant('INV-PRT-004')
class CleanupTests(PipelineFixture, TestCase):
    """An upload that ended early gives back its disk space and its messages."""

    def setUp(self):
        super().setUp()
        self.receive()
        self.folder = self.row().receipt_path

    def end(self, status='expired'):
        self.change_upload(status=status)

    def clean(self):
        return pipeline.cleanup_abandoned(self.upload_id, self.telegram)

    def test_a_running_or_finished_upload_is_never_cleaned(self):
        for status in ('receiving', 'finalizing', 'completed'):
            self.end(status)
            self.assertFalse(self.clean(), status)
        self.assertFalse(pipeline.cleanup_abandoned(uuid.uuid4(), self.telegram))
        self.assertEqual(len(os.listdir(self.folder)), 3)
        self.assertEqual(self.orphans(), [])

    def test_everything_is_given_back(self):
        for status in ('expired', 'failed'):
            with self.subTest(status):
                PartOrphan.objects.all().delete()
                self.receive()
                folder = self.row().receipt_path
                self.assertEqual(pipeline.transfer_part(self.part.pk, self.telegram), 'stored')
                StoredFilePart.objects.filter(upload_id=self.upload_id).update(updated_at=LONG_AGO)
                self.end(status)
                self.assertTrue(self.clean())
                message, = self.values('message_id')
                self.assertEqual(self.orphans(), [(self.channel.pk, message, 'abandoned_upload', self.part.pk)])
                self.assertFalse(os.path.exists(folder))
                self.assertEqual(self.row().receipt_path, '')
                rows = StoredFilePart.objects.filter(upload_id=self.upload_id)
                self.assertEqual(rows.filter(staging_deleted=True, updated_at__gt=LONG_AGO).count(), 3)
                self.assertTrue(self.clean())                       # repeating it is harmless
                self.assertEqual(PartOrphan.objects.count(), 1)

    def test_a_live_send_is_waited_for_while_the_rest_is_cleaned(self):
        claim = pipeline.claim_part(self.part.pk)
        self.end()
        self.assertFalse(self.clean())
        self.assertEqual(os.listdir(self.folder), ['p000000'])       # only the part being sent
        self.assertEqual(self.values('state', 'lease_token'), ('transferring', claim.token))
        self.assertNotEqual(self.row().receipt_path, '')

    def test_a_dead_send_is_resolved_first(self):
        pipeline.claim_part(self.part.pk)
        message = self.publish()
        self.change_part(lease_expires_at=LONG_AGO)
        self.end()
        with self.lookup_fails():
            self.assertFalse(self.clean())
        self.assertEqual((os.listdir(self.folder), self.orphans()), (['p000000'], []))
        self.assertTrue(self.clean())
        self.assertEqual(self.orphans(), [(self.channel.pk, message, 'abandoned_upload', self.part.pk)])
        self.assertEqual(self.row().receipt_path, '')

    def test_the_folder_stays_until_copies_of_retried_parts_were_searched(self):
        self.change_part(attempts=2)
        copy = self.publish()
        self.end()
        with self.lookup_fails():
            self.assertFalse(self.clean())
        self.assertNotEqual(self.row().receipt_path, '')
        self.assertTrue(self.clean())
        self.assertEqual(self.orphans(), [(self.channel.pk, copy, 'duplicate_send', self.part.pk)])

    def test_a_part_that_belongs_to_a_file_is_not_touched(self):
        stored = StoredFile(file_id='tsp_kept', original_filename='f', size_bytes=PART, uploader=self.user,
                            channel=self.channel, is_large_file=True)
        stored._split_parts = True
        stored.save()
        self.change_part(file=stored, state='stored', channel=self.channel, message_id=5)
        self.end()
        self.assertTrue(self.clean())
        self.assertEqual(self.orphans(), [])
        self.assertEqual(self.values('staging_deleted'), (False,))

    def test_failing_an_upload_closes_it_once(self):
        self.change_upload(inflight_ranges=[{'token': 'x'}], range_version=4, updated_at=LONG_AGO)
        self.assertTrue(pipeline.fail_upload(self.upload_id, 'staging_corrupted'))
        row = self.row()
        self.assertEqual((row.status, row.error_code, row.inflight_ranges, row.range_version),
                         ('failed', 'staging_corrupted', [], 5))
        self.assertGreater(row.updated_at, LONG_AGO)
        with patch('core.alerts.record_operational_alert') as alert:
            self.assertFalse(pipeline.fail_upload(self.upload_id, 'other'))
        alert.assert_not_called()
        self.assertEqual(self.row().error_code, 'staging_corrupted')


class PumpTests(PipelineFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.receive()
        self.schedule = pipeline.schedule_transfer                    # the fixture's mock
        self.schedule.reset_mock()

    def pump(self, **options):
        return pipeline.pump(self.upload_id, self.telegram, **options)

    def scheduled(self):
        calls = [call.args[0] for call in self.schedule.call_args_list]
        self.schedule.reset_mock()
        return calls

    def test_only_split_uploads_are_pumped(self):
        self.assertEqual(pipeline.pump(uuid.uuid4(), self.telegram), 'missing')
        self.change_upload(chunk_mode='parallel')
        self.assertEqual(self.pump(), 'missing')

    @override_settings(UPLOAD_PART_MAX_ATTEMPTS=3)
    def test_every_part_that_may_be_sent_now_is_scheduled(self):
        ids = [self.part_at(index).pk for index in range(3)]
        self.assertEqual(self.pump(), 'receiving')
        self.assertEqual(sorted(self.scheduled()), ids)
        self.pump(dispatch=False)
        self.assertEqual(self.scheduled(), [])
        self.change_part(attempts=3)                                  # parked
        rows = StoredFilePart.objects
        rows.filter(pk=ids[1]).update(next_eligible_at=timezone.now() + timedelta(minutes=5))
        rows.filter(pk=ids[2]).update(next_eligible_at=timezone.now() - timedelta(minutes=5), attempts=2)
        self.pump()
        self.assertEqual(self.scheduled(), [ids[2]])
        self.assertEqual(list(pipeline.parked_parts(self.row())), [self.part])

    @pytest.mark.invariant('INV-PRT-007')
    def test_a_dead_send_is_recovered_in_the_same_run(self):
        pipeline.claim_part(self.part.pk)
        self.pump(dispatch=False)
        self.assertEqual(self.values('state'), ('transferring',))     # its lease still runs
        message = self.publish()
        self.change_part(lease_expires_at=timezone.now() - timedelta(seconds=1))
        self.pump(dispatch=False)
        self.assertEqual(self.values('state', 'message_id'), ('stored', message))

    def test_stored_parts_give_back_their_disk_space(self):
        path = pipeline.part_path(self.row(), 0)
        pipeline.transfer_part(self.part.pk, self.telegram)
        self.assertTrue(os.path.exists(path))
        self.pump(dispatch=False)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.values('staging_deleted'), (True,))
        self.assertEqual(pipeline.window_end(self.row()), len(DATA))

    def test_an_ended_upload_is_cleaned_and_its_status_returned(self):
        for status in ('expired', 'failed'):
            self.receive()
            self.change_upload(status=status)
            self.assertEqual(self.pump(), status)
            self.assertEqual(self.row().receipt_path, '')

    @override_settings(UPLOAD_PART_MAX_ATTEMPTS=2)
    def test_only_a_parked_part_of_a_running_upload_can_be_retried(self):
        retry, wake = pipeline.retry_parked_part, pipeline.schedule_pump
        wake.reset_mock()
        self.assertFalse(retry(10 ** 9))
        self.change_part(attempts=1)
        self.assertFalse(retry(self.part.pk))
        self.change_part(attempts=2, last_error='telegram_send_failed', next_eligible_at=LONG_AGO, updated_at=LONG_AGO)
        self.change_upload(status='failed')
        self.assertFalse(retry(self.part.pk))
        self.change_upload(status='finalizing')
        self.assertFalse(retry(self.part.pk, expected_updated_at=timezone.now()))
        wake.assert_not_called()
        self.assertTrue(retry(self.part.pk, expected_updated_at=LONG_AGO))
        self.assertEqual(self.values('attempts', 'last_error', 'next_eligible_at'), (0, '', None))
        self.assertGreater(self.values('updated_at')[0], LONG_AGO)
        wake.assert_called_once_with(self.row().pk)


class ByteTests(PipelineFixture, TestCase):
    """Chunks land in the right part files, whatever their boundaries."""

    def test_a_chunk_may_span_several_parts(self):
        self.upload_id = self.create(DATA).json()['upload_id']
        upload = self.row()
        pipeline.write_chunk(upload, 60, DATA[60:len(DATA)])
        pipeline.write_chunk(upload, 0, DATA[:60])
        held = [open(pipeline.part_path(upload, index), 'rb').read() for index in range(3)]
        self.assertEqual(held, [DATA[:PART], DATA[PART:2 * PART], DATA[2 * PART:]])

    @pytest.mark.invariant('INV-PRT-003')
    def test_bytes_that_changed_on_disk_are_never_stored(self):
        self.upload_id = self.create(DATA).json()['upload_id']
        for offset in range(0, PART, CHUNK):
            self.chunk(self.upload_id, offset, DATA[offset:offset + CHUNK])
        part = self.part_at(0)
        self.assertTrue(pipeline.complete_part(part.pk))
        self.assertFalse(pipeline.complete_part(part.pk))
        with open(pipeline.part_path(self.row(), 0), 'r+b') as handle:
            handle.write(bytes([DATA[0] ^ 1]))
        self.assertEqual(pipeline.fold_hash(self.upload_id), 0)
        self.assertEqual((self.row().status, self.row().error_code), ('failed', 'staging_corrupted'))
        self.assertIsNone(pipeline.claim_part(part.pk))


class SchedulingTests(TestCase):
    """Work reaches the queue after the commit; a broken queue never breaks a request."""

    def test_work_is_queued_only_after_the_commit(self):
        for (task, schedule), argument in zip(SCHEDULERS.items(), (uuid.uuid4(), 12)):
            with patch(f'{task}.delay') as delay:
                with self.captureOnCommitCallbacks(execute=True):
                    schedule(argument)
                    delay.assert_not_called()
                delay.assert_called_once_with(argument if argument == 12 else str(argument))

    def test_a_broken_queue_is_logged_and_left_to_the_sweeper(self):
        messages = ('Split upload pump not queued upload=9; the sweeper will continue it.',
                    'Part transfer not queued part=9; the sweeper will continue it.')
        for (task, schedule), message in zip(SCHEDULERS.items(), messages):
            with patch(f'{task}.delay', side_effect=ConnectionError), \
                    self.assertLogs('files.parts.pipeline', 'WARNING') as logs:
                with self.captureOnCommitCallbacks(execute=True):
                    schedule(9)
            self.assertEqual([record.getMessage() for record in logs.records], [message])
