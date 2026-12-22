"""L4/L5: a Hypothesis state machine for trash, restore and purge, linked to
specs/deletion/Lifecycle.tla (INV-DEL-001, INV-DEL-002).

It drives core/recovery.py (and files/parts/lifecycle.py for files stored in
parts) with the model's action names:

    SoftDelete, StartRestore, StartPurge, StartBackup, StartRemove
        one whole operation, with Telegram answering, timing out or the process
        dying at a chosen request, and optionally a competing operation started
        while the first one is talking to Telegram
    DeadlinePasses, PurgeSettles       the clock moves
    LandDelete                         a timed-out delete is carried out after all
    ProviderLoses                      Telegram loses a copy that has a verified twin
    OperatorUnlock, OperatorReconcile  the documented manage.py recovery commands

Two things are checked. At the moment any delete reaches the fake Telegram, the
message must not be needed by a live or recoverable file (NeededMessageNeverDeleted).
After every step, a trashed file inside its window still has a usable copy of
everything (RestorableUntilDeadline), and an undisturbed owner restore succeeds.
"""
from __future__ import annotations

from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from hypothesis import settings, strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine, initialize, invariant, precondition, rule, run_state_machine_as_test,
)

from core import recovery
from core.models import (
    BackupDestination, BackupRun, DiningRoom, DiningRoomMember, FileReplica, RecoveryEvent, StoredFile,
    StoredFilePart, TelegramChannel, User,
)
from files.parts import transport as transport_module
from tests.support import hypothesis_profiles

SIZE = 4
START = timezone.now()
SETTLE = timedelta(minutes=11)
WINDOW = timedelta(days=61)
OPERATIONS = ('trash', 'restore', 'staff_restore', 'purge', 'backup', 'remove')


class ProcessDied(BaseException):
    """The worker is gone: nothing after this line of the real code runs."""


class Telegram:
    """Messages shared by the one-message seam (core.recovery) and the parts transport."""

    def __init__(self, machine):
        self.machine = machine
        self.messages = {}          # (chat, id) -> document id
        self.next_id = 100
        self.pending = []           # timed-out deletes that may still be carried out
        self.fault = None           # (request number, kind) for the running operation
        self.requests = 0
        self.on_request = None      # runs once, while an operation waits for Telegram

    def publish(self, chat, document=None):
        self.next_id += 1
        self.messages[str(chat), self.next_id] = document or self.next_id
        return self.next_id

    def _mutate(self, apply, *, late):
        """One sending/deleting request, subject to the operation's fault."""
        self.requests += 1
        kind = self.fault[1] if self.fault and self.fault[0] == self.requests else 'ok'
        if kind == 'ok':
            return apply()
        if kind.endswith('_late'):
            late()
        if kind.startswith('crash'):
            raise ProcessDied()
        raise TimeoutError('Telegram did not answer')

    def inspect(self, chat, message_id):
        if self.on_request is not None:
            hook, self.on_request = self.on_request, None
            hook()
        document = self.messages.get((str(chat), message_id))
        return None if document is None else {'size': SIZE, 'document_id': document}

    def forward(self, message_id, source, target):
        def send():
            return self.publish(target, self.messages[str(source), message_id])
        return self._mutate(send, late=send)

    def delete(self, chat, message_id):
        self._mutate(lambda: self.remove(chat, message_id), late=lambda: self.pending.append((chat, message_id)))

    def remove(self, chat, message_id):
        self.machine.assert_not_needed(str(chat), message_id)
        self.messages.pop((str(chat), message_id), None)

    def land(self):
        pending, self.pending = self.pending, []
        for chat, message_id in pending:
            self.remove(chat, message_id)


class LifecycleMachine(RuleBasedStateMachine):
    counter = 0

    def __init__(self):
        super().__init__()
        self._atomic = transaction.atomic()
        self._atomic.__enter__()
        LifecycleMachine.counter += 1
        self.number = LifecycleMachine.counter
        self.now = START
        self.telegram = Telegram(self)
        self._previous = transport_module.set_transport(self.telegram)
        self._patches = [
            patch('django.utils.timezone.now', side_effect=lambda: self.now),
            patch('core.recovery.inspect_copy', side_effect=lambda channel, message:
                  self.telegram.inspect(channel.chat_id, message) if message else None),
            patch('core.recovery.forward_message_via_user_client', side_effect=self.telegram.forward),
            patch('core.recovery.delete_message_via_user_client', side_effect=self.telegram.delete),
        ]
        for item in self._patches:
            item.start()

    def teardown(self):
        for item in reversed(self._patches):
            item.stop()
        transport_module.set_transport(self._previous)
        transaction.set_rollback(True)
        self._atomic.__exit__(None, None, None)

    @initialize(split=st.booleans(), shared=st.booleans())
    def Init(self, split, shared):
        """A file in one message or in two parts; ``shared``: a second, live file
        uses its (first) message too, as deduplication would arrange."""
        n = self.number
        self.split = split
        self.owner = User.objects.create_user(f'life-owner-{n}')
        self.staff = User.objects.create_user(f'life-staff-{n}', is_staff=True)
        self.main = TelegramChannel.objects.create(name='main', chat_id=f'-100811{n:06d}')
        self.backup = TelegramChannel.objects.create(name='backup', chat_id=f'-100822{n:06d}')
        room = DiningRoom.objects.create(name=f'life-{n}', current_channel=self.main)
        DiningRoomMember.objects.create(user=self.owner, dining_room=room)
        BackupDestination.objects.create(room=room, channel=self.backup)
        messages = [self.telegram.publish(self.main.chat_id) for _ in range(2 if split else 1)]
        fields = {'uploader': self.owner, 'channel': self.main, 'original_filename': 'f', 'mime_type': 'text/plain',
                  'is_large_file': True}
        stored = StoredFile(file_id=f'life-{n}', size_bytes=SIZE * len(messages), part_count=len(messages),
                            message_id=None if split else messages[0], **fields)
        stored._split_parts = split
        stored.save()
        self.pk = stored.pk
        if split:
            for index, message_id in enumerate(messages):
                StoredFilePart.objects.create(file=stored, index=index, offset=index * SIZE, size=SIZE, state='stored',
                                              channel=self.main, message_id=message_id, staging_deleted=True)
        self.other = None
        if shared:
            self.other = StoredFile.objects.create(file_id=f'life-other-{n}', message_id=messages[0],
                                                   size_bytes=SIZE, **fields)

    # -- what the database says -----------------------------------------------
    def file(self):
        return StoredFile.all_objects.get(pk=self.pk)

    def pieces(self):
        """For each part (or the whole one-message file): its primary, then its verified copies."""
        if self.split:
            return [[(p.channel.chat_id, p.message_id)]
                    + [(r.channel.chat_id, r.message_id) for r in p.replicas.filter(status='verified')]
                    for p in StoredFilePart.objects.filter(file_id=self.pk).order_by('index')]
        file = self.file()
        primary = (file.channel.chat_id, file.message_id)
        copies = [(r.channel.chat_id, r.message_id)
                  for r in file.replicas.select_related('channel').filter(status='verified', suppressed=False)]
        # A restored primary also has a copy row of its own: the same message, not a twin.
        return [[primary, *(copy for copy in copies if copy != primary)]]

    def in_window(self, file):
        return bool(file.deleted_at and not file.purged_at and self.now < file.recoverable_until)

    def assert_not_needed(self, chat, message_id):
        file = self.file()
        if self.other is not None:
            assert (chat, message_id) != (self.main.chat_id, self.other.message_id), \
                'INV-DEL-001: deleted a message another live file uses'
        if file.deleted_at is None or self.in_window(file):
            assert all((chat, message_id) not in piece for piece in self.pieces()), \
                'INV-DEL-001: deleted a message of a live or recoverable file'

    def uncertain(self):
        return FileReplica.objects.filter(file_id=self.pk, status__in=['copying', 'uncertain'])

    # -- running an operation ---------------------------------------------------
    def call(self, name):
        if name == 'trash':
            recovery.soft_delete(self.pk)
        elif name in ('restore', 'staff_restore'):
            recovery.restore(self.pk, self.staff if name == 'staff_restore' else self.owner)
        elif name == 'purge':
            recovery.purge(self.pk)
        elif name == 'backup':
            recovery.backup_file(self.pk, BackupRun.objects.create())
        else:
            replica = FileReplica.objects.filter(file_id=self.pk, channel=self.backup).first()
            if replica is not None:
                recovery.remove_replica(self.pk, replica.pk, self.owner)

    def run_operation(self, name, fault=None, rival=None):
        """Returns 'ok', or the name of the error the caller would have seen."""
        telegram = self.telegram
        telegram.fault, telegram.requests, telegram.on_request = fault, 0, None

        def compete():
            before = StoredFile.all_objects.filter(pk=self.pk).values().get()
            try:
                self.call(rival)
            except recovery.RecoveryConflict:
                pass
            else:
                assert rival == 'remove' and not FileReplica.objects.filter(
                    file_id=self.pk, channel=self.backup).exists(), f'{rival} ran during {name}'
            assert StoredFile.all_objects.filter(pk=self.pk).values().get() == before

        if rival is not None:
            telegram.on_request = compete
        try:
            self.call(name)
            return 'ok'
        except ProcessDied:
            # A dead process releases nothing: put its lock back.
            StoredFile.all_objects.filter(pk=self.pk).update(operation_token='dead', operation_started_at=self.now)
            return 'died'
        except (recovery.RecoveryConflict, PermissionError, TimeoutError, KeyError) as exc:
            return type(exc).__name__
        finally:
            telegram.fault = telegram.on_request = None

    # Which sending/deleting request fails, and how; "late" means it still takes effect.
    faults = st.none() | st.tuples(st.integers(1, 2), st.sampled_from(
        ['timeout', 'timeout_late', 'crash', 'crash_late']))
    rivals = st.none() | st.sampled_from(OPERATIONS)

    def locked(self):
        return bool(self.file().operation_token)

    def trashed(self):
        file = self.file()
        return file.deleted_at is not None and file.purged_at is None

    # -- rules ---------------------------------------------------------------
    # Preconditions only steer the search towards long interesting histories. What
    # they leave out (a purge too early, a restore after a purge...) has its own rule.
    @precondition(lambda self: not self.trashed())
    @rule()
    def SoftDelete(self):
        result = self.run_operation('trash')
        assert result == ('RecoveryConflict' if self.locked() else 'ok')

    @precondition(trashed)
    @rule(by_staff=st.booleans(), fault=faults, rival=rivals)
    def StartRestore(self, by_staff, fault, rival):
        file, locked, uncertain = self.file(), self.locked(), self.uncertain().exists()
        result = self.run_operation('staff_restore' if by_staff else 'restore', fault, rival)
        if self.in_window(file) and not locked and not uncertain and fault is None:
            assert result == 'ok' and self.file().deleted_at is None, f'INV-DEL-002: restore refused: {result}'
        if file.deleted_at and not self.in_window(file) and not by_staff:
            assert result != 'ok', 'the owner restored after the deadline'

    @precondition(lambda self: self.trashed() and not self.in_window(self.file()))
    @rule(fault=faults, rival=rivals)
    def StartPurge(self, fault, rival):
        self.run_operation('purge', fault, rival)

    @precondition(lambda self: self.file().deleted_at is None or self.in_window(self.file()))
    @rule()
    def PurgeTooEarly(self):
        assert self.run_operation('purge') == 'RecoveryConflict', 'INV-DEL-001: purge ran before the deadline'
        assert self.telegram.requests == 0

    @precondition(lambda self: self.file().purged_at is not None and not self.locked())
    @rule(by_staff=st.booleans())
    def RestoreAfterPurge(self, by_staff):
        assert self.run_operation('staff_restore' if by_staff else 'restore') == 'RecoveryConflict'

    @precondition(lambda self: self.file().deleted_at is None)
    @rule(fault=faults, rival=rivals)
    def StartBackup(self, fault, rival):
        self.run_operation('backup', fault, rival)

    @precondition(lambda self: FileReplica.objects.filter(file_id=self.pk, channel=self.backup).exists())
    @rule(fault=faults, rival=rivals)
    def StartRemove(self, fault, rival):
        self.run_operation('remove', fault, rival)

    @precondition(lambda self: self.telegram.pending)
    @rule()
    def LandDelete(self):
        self.telegram.land()

    @precondition(lambda self: self.in_window(self.file()))
    @rule(carried_out=st.booleans())
    def DeadlinePasses(self, carried_out):
        self.wait(WINDOW, carried_out)

    @precondition(lambda self: self.telegram.pending or self.recently_purged())
    @rule(carried_out=st.booleans())
    def PurgeSettles(self, carried_out):
        self.wait(SETTLE, carried_out)

    def recently_purged(self):
        return RecoveryEvent.objects.filter(file_id=self.pk, action='purge_interrupted',
                                            created_at__gt=self.now - SETTLE).exists()

    def wait(self, duration, carried_out):
        """No request to Telegram stays undecided this long: it happens now or never."""
        if carried_out:
            self.telegram.land()
        self.telegram.pending.clear()
        self.now += duration

    @rule(which=st.integers(0, 3))
    def ProviderLoses(self, which):
        twins = [location for piece in self.pieces()
                 for location in [item for item in piece if item in self.telegram.messages]
                 if sum(item in self.telegram.messages for item in piece) > 1]
        if twins:
            self.telegram.messages.pop(twins[which % len(twins)])

    @precondition(lambda self: self.file().operation_token == 'dead')
    @rule()
    def OperatorUnlock(self):
        call_command('recovery', 'unlock', '--file-id', self.file().file_id, '--expected-token', 'dead',
                     '--actor-id', str(self.staff.pk), '--reason', 'worker stopped', '--execute', stdout=StringIO())

    @precondition(lambda self: not self.split and not self.locked() and self.uncertain().exists())
    @rule()
    def OperatorReconcile(self):
        """The operator makes the copy by hand and records it."""
        replica = self.uncertain().first()
        source = next(item for item in self.pieces()[0] if item in self.telegram.messages)
        copy = self.telegram.publish(replica.channel.chat_id, self.telegram.messages[source])
        call_command('recovery', 'reconcile', '--file-id', self.file().file_id, '--replica-id', str(replica.pk),
                     '--message-id', str(copy), '--actor-id', str(self.staff.pk), '--reason', 'copied by hand',
                     '--execute', stdout=StringIO(), stderr=StringIO())

    # -- invariants -----------------------------------------------------------
    @invariant()
    def a_recoverable_file_keeps_a_usable_copy(self):
        file = self.file()
        if file.purged_at:
            assert file.deleted_at and file.purged_at >= file.recoverable_until, 'INV-DEL-001: purged early'
            return
        if file.deleted_at is None or self.in_window(file):
            for piece in self.pieces():
                assert any(item in self.telegram.messages for item in piece), 'INV-DEL-002: no copy left to restore'


@pytest.mark.invariant('INV-DEL-001', 'INV-DEL-002')
@override_settings(BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=False, BACKUP_REPLICA_TARGET=1, BACKUP_RECOVERY_DAYS=60)
class LifecycleMachineTests(TestCase):
    def test_lifecycle_state_machine(self):
        run_state_machine_as_test(LifecycleMachine, settings=settings(
            hypothesis_profiles.current(), stateful_step_count=hypothesis_profiles.STEPS))

    def test_the_machine_catches_finding_d2(self):
        """Random runs rarely reach D-2, so walk there (the trace of LifecycleD2.cfg)
        without the fix, to show that the machine would report it."""
        def walk():
            machine = LifecycleMachine()
            try:
                machine.Init(split=False, shared=False)
                machine.SoftDelete()
                machine.DeadlinePasses(carried_out=False)
                machine.StartPurge(fault=(1, 'timeout_late'), rival=None)
                machine.StartRestore(by_staff=True, fault=None, rival=None)
                machine.LandDelete()
            finally:
                machine.teardown()
        walk()
        with patch('core.recovery.refuse_while_purge_undecided'), \
                self.assertRaisesRegex(AssertionError, 'INV-DEL-001'):
            walk()
