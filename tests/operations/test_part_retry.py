"""Owner retry of one parked part: list, preview, confirm, receipt."""
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

import pytest
from django.db import IntegrityError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core.models import PartOrphan, ResumableUpload, StoredFile, StoredFilePart, User
from files.parts import pipeline
from operations.models import CommandReceipt
from tests.files.parts_support import PART, SplitFixture

ROOT = '/api/v1/ops/'
REAL_SCHEDULE_PUMP = pipeline.schedule_pump     # SplitFixture replaces it with a no-op


class ParkedPartFixture(SplitFixture):
    """A fully received two-part upload whose parts used their only automatic attempt."""

    def setUp(self):
        super().setUp()
        limit = override_settings(UPLOAD_PART_MAX_ATTEMPTS=1)
        limit.enable()
        self.addCleanup(limit.disable)
        self.owner = User.objects.create_user('part-owner', is_staff=True, is_superuser=True)
        self.other_owner = User.objects.create_user('second-owner', is_staff=True, is_superuser=True)
        self.staff = User.objects.create_user('part-staff', is_staff=True)
        self.telegram.script.extend(['fail'] * 2)
        self.upload_id = self.upload_all(b'a' * PART + b'b' * PART)
        self.drive(self.upload_id)
        StoredFilePart.objects.update(next_eligible_at=None)
        self.part = StoredFilePart.objects.get(upload_id=self.upload_id, index=1)
        assert (self.part.state, self.part.attempts) == ('staged', 1)
        self.client.force_login(self.owner)

    def post(self, route, payload, client=None):
        return (client or self.client).post(ROOT + route, json.dumps(payload), content_type='application/json')

    def listed(self):
        response = self.client.get(ROOT + 'uploads/parked-parts/')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['results']

    def row(self):
        return next(item for item in self.listed() if item['id'] == self.part.pk)

    def preview(self, client=None, **changes):
        return self.post('commands/retry-part/preview/', {
            'part_id': self.part.pk, 'state_version': self.row()['state_version'],
            'reason': 'Session worker repaired', **changes}, client)

    def previewed(self, client=None):
        response = self.preview(client)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['command']['id']

    def execute(self, receipt_id, key=None, client=None):
        return self.post('commands/retry-part/execute/',
                         {'preview_id': receipt_id, 'idempotency_key': key or str(uuid.uuid4())}, client)

    def change(self, **values):
        """A concurrent pipeline action: like every real one, it moves updated_at."""
        StoredFilePart.objects.filter(pk=self.part.pk).update(updated_at=timezone.now(), **values)

    def snapshot(self):
        return StoredFilePart.objects.filter(pk=self.part.pk).values().get()

    def assert_conflict(self, receipt_id, message):
        before = self.snapshot()
        response = self.execute(receipt_id)
        self.assertEqual((response.status_code, response.json()['code']), (409, 'command_conflict'), response.content)
        self.assertIn(message, response.json()['error'])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(CommandReceipt.objects.get(pk=receipt_id).status, 'conflict')


class ParkedPartListTests(ParkedPartFixture, TestCase):
    @pytest.mark.invariant('INV-PRT-009')
    def test_parked_parts_are_listed_with_what_the_owner_needs(self):
        row = self.row()
        self.assertEqual(len(self.listed()), 2)
        self.assertEqual((row['filename'], row['part_number'], row['part_count'], row['size_bytes'], row['attempts']),
                         ('big.bin', 2, 2, PART, 1))
        self.assertEqual((row['reason_code'], row['retry_available'], row['retry_blocker']),
                         ('telegram_send_failed', True, None))

    def test_unrecognised_error_text_never_leaves_the_server(self):
        secret = 'RPCError -100555 session=abc'
        StoredFilePart.objects.filter(pk=self.part.pk).update(last_error=secret)
        self.assertEqual(self.row()['reason_code'], 'transfer_failed')
        receipt_id = self.previewed()
        responses = [self.client.get(ROOT + 'uploads/parked-parts/'), self.execute(receipt_id),
                     self.client.get(ROOT + f'commands/{receipt_id}/'), self.client.get(ROOT + 'audit/')]
        for response in responses:
            self.assertLess(response.status_code, 300)
            self.assertNotIn(secret, response.content.decode())

    def test_healthy_and_ended_parts_are_not_listed(self):
        StoredFilePart.objects.filter(pk=self.part.pk).update(attempts=0)
        self.assertNotIn(self.part.pk, [item['id'] for item in self.listed()])
        ResumableUpload.objects.filter(pk=self.upload_id).update(status='failed')
        self.assertEqual(self.listed(), [])

    def test_only_an_active_superuser_with_csrf_may_use_any_endpoint(self):
        receipt_id = self.previewed()
        inactive = User.objects.create_user('inactive-owner', is_superuser=True)
        calls = [lambda c: c.get(ROOT + 'uploads/parked-parts/'),
                 lambda c: self.post('commands/retry-part/preview/', {}, c),
                 lambda c: self.execute(receipt_id, client=c)]
        anonymous = Client()
        clients = []
        for user in (self.user, self.staff, inactive):
            clients.append(Client())
            clients[-1].force_login(user)
        User.objects.filter(pk=inactive.pk).update(is_active=False)
        for call in calls:
            self.assertEqual(call(anonymous).status_code, 401)
            self.assertEqual([call(c).status_code for c in clients[:2]], [403, 403])
            self.assertIn(call(clients[2]).status_code, (401, 403))
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.owner)
        self.assertEqual([call(strict).status_code for call in calls[1:]], [403, 403])
        self.assertEqual(self.client.get(ROOT + 'commands/retry-part/preview/').status_code, 405)
        self.part.refresh_from_db()
        self.assertEqual(self.part.attempts, 1)


class PartRetryCommandTests(ParkedPartFixture, TestCase):
    @pytest.mark.invariant('INV-OPS-001')
    def test_receipt_precedes_the_effect_and_one_key_executes_once(self):
        version = self.row()['state_version']
        receipt_id = self.previewed()
        receipt = CommandReceipt.objects.get(pk=receipt_id)
        self.assertEqual((receipt.actor_id, receipt.part_id, receipt.job_id, receipt.reason, receipt.expected_version,
                          receipt.status),
                         (self.owner.pk, self.part.pk, None, 'Session worker repaired', version, 'previewed'))
        self.part.refresh_from_db()
        self.assertEqual(self.part.attempts, 1)         # a preview changes nothing

        key, seen = str(uuid.uuid4()), []
        real = pipeline.retry_parked_part

        def effect(*args, **kwargs):
            seen.append(CommandReceipt.objects.get(pk=receipt_id).status)
            return real(*args, **kwargs)

        with patch('files.parts.pipeline.retry_parked_part', side_effect=effect):
            first, replay = self.execute(receipt_id, key), self.execute(receipt_id, key)
            other_key = self.execute(receipt_id)
        self.assertEqual((first.status_code, replay.status_code, other_key.status_code), (202, 202, 409))
        self.assertEqual(first.json(), replay.json())
        self.assertEqual(seen, ['accepted'])            # recorded first, applied once
        command = first.json()['command']
        self.assertEqual((command['action'], command['part_number'], command['job_id']), ('retry_part', 2, None))
        self.assertEqual(command['result'], {'part_id': self.part.pk, 'upload_id': self.upload_id, 'part_number': 2,
                                             'part_count': 2, 'dispatch': 'queued'})
        self.part.refresh_from_db()
        self.assertEqual((self.part.attempts, self.part.state), (0, 'staged'))
        audit = self.client.get(ROOT + 'audit/').json()['commands']
        self.assertEqual([(c['id'], c['status'], c['reason']) for c in audit],
                         [(receipt_id, 'accepted', 'Session worker repaired')])

    @pytest.mark.invariant('INV-OPS-001')
    def test_a_failed_effect_leaves_no_accepted_receipt(self):
        receipt_id = self.previewed()
        with patch('files.parts.pipeline.retry_parked_part', return_value=False):
            self.assert_conflict(receipt_id, 'Part changed')

    @pytest.mark.invariant('INV-PRT-009')
    def test_owner_retry_of_each_parked_part_finishes_the_upload(self):
        for part in StoredFilePart.objects.filter(upload_id=self.upload_id):
            self.part = part
            self.assertEqual(self.execute(self.previewed()).status_code, 202)
        self.assertEqual(self.listed(), [])
        self.assertEqual(self.drive(self.upload_id), 'completed')
        self.assertEqual(StoredFile.objects.get().size_bytes, 2 * PART)

    def test_the_pump_is_enqueued_only_after_commit(self):
        receipt_id = self.previewed()
        with patch('files.parts.pipeline.schedule_pump', REAL_SCHEDULE_PUMP), \
                patch('files.tasks.pump_split_upload_task.delay') as delay:
            with self.captureOnCommitCallbacks() as callbacks:
                self.assertEqual(self.execute(receipt_id).status_code, 202)
            delay.assert_not_called()
            for callback in callbacks:
                callback()
            delay.assert_called_once_with(self.upload_id)

    def test_reason_and_identifiers_are_validated(self):
        for changes in ({'reason': ''}, {'reason': '    x    '}, {'reason': 'x' * 201}, {'reason': None},
                        {'part_id': '1'}, {'part_id': True}, {'part_id': 2 ** 70}, {'state_version': 0}):
            self.assertEqual(self.preview(**changes).status_code, 400, changes)
        self.assertEqual(self.preview(part_id=999999).status_code, 404)
        receipt_id = self.previewed()
        self.assertEqual(self.execute(receipt_id, 'not-a-uuid').status_code, 400)
        self.assertEqual(self.execute(str(uuid.uuid4())).status_code, 404)

    def test_preview_expires_after_five_minutes(self):
        receipt_id = self.previewed()
        CommandReceipt.objects.filter(pk=receipt_id).update(created_at=timezone.now() - timedelta(minutes=5, seconds=1))
        self.assert_conflict(receipt_id, 'Preview expired')

    def test_an_idempotency_key_cannot_be_reused_for_another_part(self):
        key = str(uuid.uuid4())
        self.assertEqual(self.execute(self.previewed(), key).status_code, 202)
        self.part = StoredFilePart.objects.get(upload_id=self.upload_id, index=0)
        receipt_id = self.previewed()
        self.assertEqual(self.execute(receipt_id, key).status_code, 409)
        self.part.refresh_from_db()
        self.assertEqual(self.part.attempts, 1)

    def test_receipts_are_bound_to_their_owner_and_their_command(self):
        receipt_id = self.previewed()
        other = Client()
        other.force_login(self.other_owner)
        self.assertEqual(self.execute(receipt_id, client=other).status_code, 404)
        wrong_command = self.post('commands/retry/execute/',
                                  {'preview_id': receipt_id, 'idempotency_key': str(uuid.uuid4())})
        self.assertEqual(wrong_command.status_code, 404)
        self.assertEqual(CommandReceipt.objects.get(pk=receipt_id).status, 'previewed')

    def test_ineligible_parts_cannot_be_previewed(self):
        self.change(next_eligible_at=timezone.now() + timedelta(minutes=5))
        self.assertEqual(self.row()['retry_blocker'], 'The provider retry delay has not elapsed.')
        self.assertEqual(self.preview().status_code, 409)
        self.change(next_eligible_at=None)
        with self.settings(FEATURE_FLAGS={'split_uploads': True, 'upload_retry': False}):
            self.assertEqual(self.preview().status_code, 409)
        pipeline.remove_staging_file(pipeline.part_path(ResumableUpload.objects.get(pk=self.upload_id), 1))
        self.assertIn('missing', self.row()['retry_blocker'])
        self.assertEqual(self.preview().status_code, 409)
        self.assertFalse(CommandReceipt.objects.exists())

    def test_every_receipt_has_exactly_one_target(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            CommandReceipt.objects.create(actor=self.owner, expected_version=1, reason='no target')

    @pytest.mark.invariant('INV-PRT-004')
    def test_a_late_duplicate_from_before_the_retry_is_still_cleaned_up(self):
        for part in StoredFilePart.objects.filter(upload_id=self.upload_id):
            self.part = part
            self.assertEqual(self.execute(self.previewed()).status_code, 202)
        # The send that had seemed lost turns out to have been published.
        self.telegram.next_id += 1
        late = self.telegram.next_id
        self.telegram.messages[(self.channel.chat_id, late)] = {
            'data': b'b' * PART, 'caption': f'TeleStore operation:{self.part.operation_token}', 'document_id': 'late'}
        self.assertEqual(self.drive(self.upload_id), 'completed')
        self.assertEqual(PartOrphan.objects.get().message_id, late)
        pipeline.delete_orphans(self.telegram)
        self.assertEqual(len(self.telegram.message_ids()), 2)


@pytest.mark.invariant('INV-PRT-009')
class PartRetryRaceTests(ParkedPartFixture, TestCase):
    """What another owner or a worker may do between preview and confirm."""

    def test_stale_preview_is_refused(self):
        self.assertEqual(self.preview(state_version=1).status_code, 409)

    def test_part_that_recovered_meanwhile_is_not_reset(self):
        for values in ({'state': 'stored', 'message_id': 77, 'attempts': 1},
                       {'state': 'transferring', 'lease_token': uuid.uuid4(), 'attempts': 1}, {'attempts': 0}):
            with self.subTest(values), transaction.atomic():
                receipt_id = self.previewed()
                self.change(**values)
                self.assert_conflict(receipt_id, 'no longer waiting')
                transaction.set_rollback(True)

    def test_upload_that_ended_meanwhile_is_refused(self):
        for status in ('expired', 'failed', 'completed'):
            with self.subTest(status), transaction.atomic():
                receipt_id = self.previewed()
                ResumableUpload.objects.filter(pk=self.upload_id).update(status=status)
                self.assert_conflict(receipt_id, 'already ended')
                transaction.set_rollback(True)
        receipt_id = self.previewed()
        ResumableUpload.objects.filter(pk=self.upload_id).update(status='receiving', expires_at=timezone.now())
        self.assert_conflict(receipt_id, 'expired')

    def test_second_owner_gets_a_conflict(self):
        other = Client()
        other.force_login(self.other_owner)
        mine, theirs = self.previewed(), self.previewed(other)
        self.assertEqual(self.execute(theirs, client=other).status_code, 202)
        self.assert_conflict(mine, 'no longer waiting')

    def test_part_retried_and_parked_again_needs_a_new_preview(self):
        receipt_id = self.previewed()
        self.change(attempts=0)
        self.change(attempts=1)             # looks the same, but it is a newer failure
        self.assert_conflict(receipt_id, 'Part changed')

    def test_compare_and_swap_refuses_a_change_after_the_check(self):
        before = StoredFilePart.objects.get(pk=self.part.pk).updated_at
        self.change(attempts=1)
        current = self.snapshot()
        self.assertFalse(pipeline.retry_parked_part(self.part.pk, expected_updated_at=before))
        self.assertEqual(self.snapshot(), current)
        self.assertTrue(pipeline.retry_parked_part(self.part.pk, expected_updated_at=current['updated_at']))


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL row locks')
class PartRetryThreadTests(ParkedPartFixture, TransactionTestCase):
    def race(self, attempts):
        start = Barrier(len(attempts))

        def participant(attempt):
            client, receipt_id, key = attempt
            try:
                start.wait(timeout=10)
                return self.execute(receipt_id, key, client).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(attempts)) as executor:
            return sorted(executor.map(participant, attempts))

    def clients(self):
        mine, theirs = Client(), Client()
        mine.force_login(self.owner)
        theirs.force_login(self.other_owner)
        return mine, theirs

    @pytest.mark.invariant('INV-OPS-001')
    def test_double_click_is_one_retry(self):
        mine, _ = self.clients()
        again, _ = self.clients()
        receipt_id, key = self.previewed(), str(uuid.uuid4())
        self.assertEqual(self.race([(mine, receipt_id, key), (again, receipt_id, key)]), [202, 202])
        self.assertEqual(CommandReceipt.objects.filter(status='accepted').count(), 1)

    @pytest.mark.invariant('INV-PRT-009')
    def test_two_owners_give_one_retry_and_one_conflict(self):
        mine, theirs = self.clients()
        attempts = [(mine, self.previewed(mine), str(uuid.uuid4())), (theirs, self.previewed(theirs), str(uuid.uuid4()))]
        self.assertEqual(self.race(attempts), [202, 409])
        self.assertEqual(CommandReceipt.objects.filter(status='accepted').count(), 1)


class PartReceiptMigrationTests(TransactionTestCase):
    BEFORE = [('operations', '0005_stream_collection_coverage')]
    AFTER = [('operations', '0006_part_retry_receipts')]

    def migrate(self, target):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(target)
        return executor.loader.project_state(target).apps

    def tearDown(self):
        CommandReceipt.objects.all().delete()
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_existing_receipts_survive_forward_back_forward_and_part_receipts_block_reversal(self):
        apps = self.migrate(self.BEFORE)
        user = apps.get_model('core', 'User').objects.create(username='receipt-migration')
        channel = apps.get_model('core', 'TelegramChannel').objects.create(name='m', chat_id='-1009')
        job = apps.get_model('core', 'UploadJob').objects.create(user=user, channel=channel, original_filename='a',
                                                               mime_type='text/plain', size_bytes=1)
        receipt = apps.get_model('operations', 'CommandReceipt').objects.create(
            actor_id=user.pk, job_id=job.pk, expected_version=3, reason='kept as is')
        for target in (self.AFTER, self.BEFORE, self.AFTER):
            apps = self.migrate(target)
            kept = apps.get_model('operations', 'CommandReceipt').objects.get(pk=receipt.pk)
            self.assertEqual((kept.job_id, kept.expected_version, kept.reason), (job.pk, 3, 'kept as is'))
        part = StoredFilePart.objects.create(index=0, offset=0, size=1)
        CommandReceipt.objects.create(actor_id=user.pk, part=part, expected_version=1, reason='part receipt')
        with self.assertRaisesRegex(RuntimeError, 'audit records'):
            self.migrate(self.BEFORE)
        self.assertEqual(CommandReceipt.objects.count(), 2)
