"""L4: a Hypothesis state machine for share links, linked to specs/sharing/Links.tla (INV-SHR-001).

It drives the real share, view, download, delete and restore endpoints with the
model's action names:

    Share / ChangeExpiry / Unshare     POST /files/share/<id>/
    Trash                              TrashRead then RecoveryWrite, optionally with
                                       share requests landing between the two
    Restore                            RestoreRead then RecoveryWrite (owner or staff)
    Tick                               the clock moves on

After every step each link ever handed out is opened anonymously. It must work
exactly when it belongs to the current share and has not expired.
"""
import json
import logging
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.db import transaction
from django.http import HttpResponse
from django.test import Client, TestCase
from django.utils import timezone
from hypothesis import settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule, run_state_machine_as_test

from core import recovery
from core.models import APIKey, StoredFile, TelegramChannel, User
from tests.support import hypothesis_profiles

NEVER = 0
MAX_TIME = 6                                   # minutes, like the model's clock units
expiries = st.integers(NEVER, MAX_TIME)
START = timezone.now().replace(microsecond=0)


class ShareMachine(RuleBasedStateMachine):
    counter = 0

    def __init__(self):
        super().__init__()
        self._atomic = transaction.atomic()
        self._atomic.__enter__()
        ShareMachine.counter += 1
        number = ShareMachine.counter
        self.file_id = f'link-machine-{number}'
        self.owner = User.objects.create_user(f'link-owner-{number}')
        self.staff = User.objects.create_user(f'link-staff-{number}', is_staff=True)
        key = APIKey.generate_key()
        APIKey.objects.create(user=self.owner, key=key)
        channel = TelegramChannel.objects.create(name='links', chat_id=f'-100888{number:06d}')
        StoredFile.objects.create(file_id=self.file_id, message_id=1, uploader=self.owner, channel=channel,
                                  original_filename='l.txt', mime_type='text/plain', size_bytes=4)
        self.api = Client(HTTP_X_API_KEY=key)
        self.anonymous = Client()
        # The model's variables.
        self.pub, self.exp, self.trashed, self.now = False, NEVER, False, 0
        self.share = 0                         # which share this is: any change starts a new one
        self.issued = {}                       # share -> (view URL, download URL, expiry)
        self._patches = [
            patch('django.utils.timezone.now', side_effect=lambda: START + timedelta(minutes=self.now)),
            patch('files.views.build_storage_stream_response', side_effect=lambda *a, **k: HttpResponse(b'bytes')),
            patch('core.recovery.inspect_copy', return_value={'size': 4, 'document_id': 7}),
        ]
        for item in self._patches:
            item.start()

    def teardown(self):
        for item in reversed(self._patches):
            item.stop()
        transaction.set_rollback(True)
        self._atomic.__exit__(None, None, None)

    # -- helpers -------------------------------------------------------------
    def post_share(self, **body):
        return self.api.post(f'/files/share/{self.file_id}/', json.dumps(body), content_type='application/json')

    def ask(self, exp):
        """One share request; returns nothing, updates the model like SetSharing(ask)."""
        body = {'is_public': True}
        if exp != NEVER:
            body['expires_at'] = (START + timedelta(minutes=exp)).isoformat()
        response = self.post_share(**body)
        if exp != NEVER and exp <= self.now:
            assert response.status_code == 400, response.content
            return
        assert response.status_code == 200, response.content
        if not self.pub or exp != self.exp:
            self.share += 1                    # asking for the same share again changes nothing
        self.pub, self.exp = True, exp
        if exp != NEVER:
            payload = response.json()
            self.issued[self.share] = (payload['share_view_url'], payload['share_download_url'], exp)

    def withdraw(self):
        assert self.post_share(is_public=False).status_code == 200
        self.pub, self.exp = False, NEVER

    def recovery_write(self, trashed):
        self.pub, self.exp, self.trashed = False, NEVER, trashed

    def opens(self, url):
        status = self.anonymous.get(url.replace('http://testserver', '')).status_code
        assert status in (200, 403, 404), status
        return status == 200

    # -- rules ---------------------------------------------------------------
    @precondition(lambda self: not self.trashed and not self.pub)
    @rule(exp=expiries)
    def Share(self, exp):
        self.ask(exp)

    @precondition(lambda self: not self.trashed and self.pub)
    @rule(exp=expiries)
    def ChangeExpiry(self, exp):
        self.ask(exp)

    @precondition(lambda self: not self.trashed and self.pub)
    @rule()
    def Unshare(self):
        self.withdraw()

    @precondition(lambda self: not self.trashed)
    @rule(during=st.lists(st.one_of(st.none(), expiries), max_size=3))
    def Trash(self, during):
        """TrashRead, share requests by another tab (None = un-share), RecoveryWrite."""
        exclusive = recovery.exclusive

        @contextmanager
        def interleaved(file_pk):
            with exclusive(file_pk) as file:
                for exp in during:
                    self.withdraw() if exp is None else self.ask(exp)
                yield file
        with patch('core.recovery.exclusive', interleaved):
            assert self.api.delete(f'/files/delete/{self.file_id}/').status_code == 200
        self.recovery_write(trashed=True)

    @precondition(lambda self: self.trashed)
    @rule()
    def ShareWhileTrashed(self):
        assert self.post_share(is_public=True).status_code == 404

    @rule(by_staff=st.booleans())
    def Restore(self, by_staff):
        was_live = not self.trashed
        pk = StoredFile.all_objects.get(file_id=self.file_id).pk
        recovery.restore(pk, self.staff if by_staff else self.owner)
        if was_live and not by_staff:
            return                             # nothing to restore: the owner's request changes nothing
        self.recovery_write(trashed=False)

    @precondition(lambda self: self.now < MAX_TIME)
    @rule()
    def Tick(self):
        self.now += 1

    # -- invariants -----------------------------------------------------------
    @invariant()
    def links_work_only_while_their_share_is_current(self):
        everyone = self.pub and self.exp == NEVER and not self.trashed
        for mode in ('view', 'download'):
            assert self.opens(f'/files/{mode}/{self.file_id}/') == everyone, f'plain {mode} URL'
        for share, (view, download, exp) in self.issued.items():
            current = self.pub and share == self.share
            works = everyone or (current and self.now < exp)
            # Both URLs of the current share; one of the two for older ones.
            for url in ((view, download) if current else (view,) if share % 2 else (download,)):
                assert self.opens(url) == works, (
                    f'link with expiry {exp} at time {self.now}: expected {"open" if works else "closed"}')


@pytest.mark.invariant('INV-SHR-001')
class ShareMachineTests(TestCase):
    def run_machine(self, machine, **overrides):
        logging.getLogger('django.request').setLevel(logging.ERROR)  # thousands of expected refusals
        self.addCleanup(logging.getLogger('django.request').setLevel, logging.NOTSET)
        if hypothesis_profiles.PROFILE == 'ci':
            overrides['max_examples'] = 20     # every step opens every link through the real views
        run_state_machine_as_test(machine, settings=settings(
            hypothesis_profiles.current(), stateful_step_count=hypothesis_profiles.STEPS, **overrides))

    def test_links_follow_the_model(self):
        self.run_machine(ShareMachine)
