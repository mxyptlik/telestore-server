"""L4: nobody reads, lists or changes what is not theirs (INV-ACC-001).

Hypothesis generates a victim's account (files that are live, trashed, past their
deadline, purged, shared, shared with an expiry, expired, stored in parts; folders,
extra copies, upload receipts and jobs). Then every endpoint in the URL
configuration is called as every kind of outsider. An outsider must get a refusal
for anything of the victim's, see nothing of it in any answer, and leave every row
of it unchanged. Shared files are the exception, exactly as far as the share goes.

Endpoints are discovered, not listed: each named route must be classified below,
so adding an endpoint without deciding who may call it fails
``test_every_endpoint_is_classified``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from contextlib import contextmanager
from datetime import timedelta
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import F
from django.http import HttpResponse
from django.test import Client, TestCase
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart
from django.urls import URLPattern, get_resolver
from django.utils import timezone
from hypothesis import Phase, given, settings as hsettings, strategies as st

from core.access import ROUTE_RULES
from core.models import (
    APIKey, BackupRun, DiningRoom, DiningRoomMember, DispatchOutbox, FileReplica, Folder, PartReplica, RecoveryEvent,
    ResumableUpload, StoredFile, StoredFilePart, TelegramChannel, UploadAttempt, UploadJob, User,
)
from core.views import serve_react_app
from files.views import make_share_token
from tests.support import hypothesis_profiles

# -- who may call what ---------------------------------------------------------
# object:     the path names something of the victim's: always refused to outsiders.
# shared:     like object, except that a valid public share opens it.
# collection: outsiders may call it for themselves; it never shows or touches the victim's things.
# platform:   the owner console and backup service: refused to everyone who is not staff/owner.
OBJECT = {
    'file_folder_detail', 'file_metadata', 'permanently_delete_file', 'restore_file', 'file_replicas',
    'delete_replica', 'api_resumable_upload_chunk', 'api_complete_resumable_upload', 'resumable_upload_chunk',
    'complete_resumable_upload', 'upload_status', 'upload_job_status', 'upload_request_status', 'retry_upload',
    'update_file_sharing', 'delete_file_api', 'delete_file_session',
}
SHARED = {'view_file', 'download_file'}
COLLECTION = {
    'file_library', 'file_folders', 'file_trash', 'upload_file', 'upload_file_session', 'api_create_resumable_upload',
    'create_resumable_upload', 'upload_dedup_check', 'api_upload_dedup_check', 'list_files',
    'uploaded_files_page_json', 'dashboard_home_json', 'storage_usage_json', 'analytics_page_json', 'api_keys_json',
    'generate_api_key', 'delete_api_key',
}
PLATFORM = {
    'backup_dining_rooms', 'backup_status', 'ops_backups', 'ops_overview', 'ops_timeseries', 'ops_users',
    'ops_uploads', 'ops_downloads', 'ops_failed_uploads', 'ops_services', 'ops_incidents', 'ops_audit',
    'ops_retry_preview', 'ops_retry_execute', 'ops_command_status', 'ops_parked_parts', 'ops_part_retry_preview',
    'ops_part_retry_execute',
}
# Not called here: they take no file, folder, share, key or upload of anyone.
OUT_OF_SCOPE = {
    **dict.fromkeys(['liveness', 'readiness', 'client_library_docs_json', 'csrf_cookie'], 'no user data'),
    **dict.fromkeys(['password_reset_request', 'password_reset_confirm', 'signup', 'login', 'logout', 'signup_json',
                     'login_json', 'google_auth_json', 'logout_json', 'session_status', 'current_user',
                     'settings_json', 'settings_profile_update', 'settings_password_update',
                     'settings_preferences_update', 'settings_revoke_session'],
                    "sign-in and the caller's own account (tests/authentication)"),
}
CLASSIFIED = OBJECT | SHARED | COLLECTION | PLATFORM | set(OUT_OF_SCOPE)
# Staff may do this to any file by design (permission files.restore_any, backups.*).
STAFF_MAY = {'restore_file', 'backup_dining_rooms', 'backup_status'}

REFUSED = {400, 401, 403, 404, 405, 409, 410, 415}
SECRET = 'SECRET'                               # in every name the victim chose


def endpoints(patterns=None, prefix='/'):
    """(name, route) of every endpoint except Django's admin and the static app pages."""
    found = []
    for entry in (get_resolver().url_patterns if patterns is None else patterns):
        route = prefix + str(entry.pattern)
        if isinstance(entry, URLPattern):
            if entry.callback is not serve_react_app:
                found.append((entry.name, route))
        elif entry.app_name != 'admin':
            found.extend(endpoints(entry.url_patterns, route))
    return found


def unclassified(found):
    return sorted(route for name, route in found if name not in CLASSIFIED)


# -- the victim's world ----------------------------------------------------------
FILE_KINDS = ('live', 'trashed', 'past_deadline', 'purged', 'shared', 'shared_until', 'share_expired')
file_plans = st.lists(st.tuples(st.sampled_from(FILE_KINDS), st.booleans(), st.booleans()), min_size=1, max_size=4)
worlds = st.fixed_dictionaries({
    'files': file_plans,                        # kind, stored in parts, has an extra copy
    'receipt_mode': st.sampled_from(['sequential', 'parallel']),
    'job_status': st.sampled_from(['pending', 'failed', 'success']),
})


class World:
    def __init__(self, plan):
        now = timezone.now()
        tag = uuid.uuid4().hex[:8]
        self.channel = TelegramChannel.objects.create(name='acc', chat_id=f'-100{uuid.uuid4().int % 10 ** 10}')
        backup = TelegramChannel.objects.create(name='acc-b', chat_id=f'-100{uuid.uuid4().int % 10 ** 10}')
        self.victim, self.key, self.raw_key = self.account(f'victim-{SECRET}-{tag}')
        self.sibling_raw = APIKey.generate_key()
        APIKey.objects.create(user=self.victim, name=f'{SECRET}-sibling', key=self.sibling_raw)
        intruder, _key, intruder_raw = self.account(f'intruder-{tag}')
        staff, _key, staff_raw = self.account(f'staff-{tag}', is_staff=True)
        _disabled, _key, disabled_raw = self.account(f'disabled-{tag}', is_active=False)
        self.own_file = StoredFile.objects.create(
            file_id=f'own-{tag}', message_id=1, uploader=intruder, channel=self.channel, original_filename='mine',
            mime_type='text/plain', size_bytes=1)
        self.outsiders = {
            'anonymous': Client(), 'bad key': Client(HTTP_X_API_KEY='sk-not-a-key'),
            'disabled account': Client(HTTP_X_API_KEY=disabled_raw),
            'other session': Client(), 'other key': Client(HTTP_X_API_KEY=intruder_raw),
            'staff session': Client(), 'staff key': Client(HTTP_X_API_KEY=staff_raw),
        }
        self.outsiders['other session'].force_login(intruder)
        self.outsiders['staff session'].force_login(staff)
        # The victim's second key owns the same files but none of the first key's uploads.
        self.sibling = Client(HTTP_X_API_KEY=self.sibling_raw)

        parent = Folder.objects.create(owner=self.victim, name=f'{SECRET}-folder')
        self.folders = [parent, Folder.objects.create(owner=self.victim, name=f'{SECRET}-child', parent=parent)]
        self.digest = hashlib.sha256(tag.encode()).hexdigest()
        self.files, self.kinds, self.replicas = [], {}, []
        for index, (kind, in_parts, copied) in enumerate(plan['files']):
            self.add_file(f'fid-{tag}-{index}', index, kind, in_parts, copied, backup, now)
        self.request_id = uuid.uuid4()
        self.receipts = [
            ResumableUpload.objects.create(
                user=self.victim, api_key=key, request_key=request_key, expected_sha256=self.digest,
                channel=self.channel, original_filename=f'{SECRET}-receipt', mime_type='text/plain',
                expected_size_bytes=4, receipt_path='', chunk_mode=plan['receipt_mode'],
                expires_at=now + timedelta(days=1))
            for key, request_key in ((None, None), (self.key, uuid.uuid4()))]
        stored = next((f for f in self.files if f.deleted_at is None), None)
        self.job = UploadJob.objects.create(
            user=self.victim, api_key=self.key, original_filename=f'{SECRET}-job', mime_type='text/plain',
            size_bytes=4, staged_path='', channel=self.channel, task_id=str(uuid.uuid4()),
            status=plan['job_status'], phase={'success': 'completed'}.get(plan['job_status'],
                                                                          plan['job_status'].replace('pending', 'queued')),
            error_message=f'{SECRET} failure', stored_file=stored if plan['job_status'] == 'success' else None,
            idempotency_key=f'api:{self.request_id}')
        self.run = BackupRun.objects.create()

    def account(self, name, **flags):
        user = User.objects.create_user(name, email=f'{name}@example.test', **flags)
        room = DiningRoom.objects.create(name=name, current_channel=self.channel)
        DiningRoomMember.objects.create(user=user, dining_room=room)
        raw = APIKey.generate_key()
        return user, APIKey.objects.create(user=user, name=f'{name}-key', key=raw), raw

    def add_file(self, file_id, index, kind, in_parts, copied, backup, now):
        trashed = kind in ('trashed', 'past_deadline', 'purged')
        until = None if not trashed else now + timedelta(days=60 if kind == 'trashed' else -1)
        stored = StoredFile(
            file_id=file_id, message_id=None if in_parts else 10 + index, uploader=self.victim, api_key=self.key,
            channel=self.channel, folder=self.folders[index % 2], original_filename=f'{SECRET}-{kind}-{index}',
            display_name=f'{SECRET}-display-{index}', mime_type='text/plain', size_bytes=4,
            part_count=2 if in_parts else 1, content_sha256=self.digest,
            deleted_at=now - timedelta(days=61) if trashed else None, recoverable_until=until,
            purged_at=now if kind == 'purged' else None, is_public=kind.startswith('share'),
            public_expires_at={'shared_until': now + timedelta(hours=1),
                               'share_expired': now - timedelta(seconds=1)}.get(kind))
        stored._split_parts = in_parts
        stored.save()
        if copied:
            replica = FileReplica.objects.create(file=stored, channel=backup, message_id=None if in_parts else 50,
                                                 status='verified')
            self.replicas.append(replica)
        if in_parts:
            for number in range(2):
                part = StoredFilePart.objects.create(file=stored, index=number, offset=2 * number, size=2,
                                                     state='stored', channel=self.channel, message_id=100 + number)
                if copied:
                    PartReplica.objects.create(part=part, file_replica=replica, channel=backup, status='verified',
                                               message_id=200 + number)
        self.files.append(stored)
        self.kinds[file_id] = kind

    def snapshot(self):
        """Every row that belongs to the victim."""
        mine = {'uploader': self.victim}
        rows = {
            'files': StoredFile.all_objects.filter(**mine), 'folders': Folder.objects.filter(owner=self.victim),
            'copies': FileReplica.objects.filter(file__uploader=self.victim),
            'parts': StoredFilePart.objects.filter(file__uploader=self.victim),
            'part copies': PartReplica.objects.filter(part__file__uploader=self.victim),
            'receipts': ResumableUpload.objects.filter(user=self.victim),
            'jobs': UploadJob.objects.filter(user=self.victim),
            'attempts': UploadAttempt.objects.filter(upload_job__user=self.victim),
            'outbox': DispatchOutbox.objects.filter(upload_job__user=self.victim),
            'keys': APIKey.objects.filter(user=self.victim),
            'recovery events': RecoveryEvent.objects.filter(file__uploader=self.victim),
        }
        found = {name: list(query.order_by('pk').values()) for name, query in rows.items()}
        for key in found['keys']:
            del key['last_used']                # the victim's other key is one of the callers
        return found

    def paths(self, route):
        """The route filled in with each victim object it can name: (path, file or None)."""
        if '<str:file_id>' in route:
            for stored in self.files:
                path = route.replace('<str:file_id>', stored.file_id)
                if '<int:replica_id>' in path:
                    copies = [r.pk for r in self.replicas if r.file_id == stored.pk] or [1]
                    path = path.replace('<int:replica_id>', str(copies[0]))
                yield path, stored
            return
        values = {
            '<uuid:folder_id>': [f.pk for f in self.folders], '<uuid:upload_id>': [r.pk for r in self.receipts],
            '<int:upload_id>': [self.job.pk], '<str:task_id>': [self.job.task_id],
            '<uuid:request_id>': [self.request_id], '<uuid:run_id>': [self.run.pk],
            '<uuid:receipt_id>': [uuid.uuid4()],
        }
        for marker, ids in values.items():
            if marker in route:
                for value in ids:
                    yield route.replace(marker, str(value)), None
                return
        assert '<' not in route, f'teach World.paths about {route}'
        yield route, None

    def bodies(self, name, method):
        """Requests that would succeed for the victim, or that point at the victim's things."""
        folder = str(self.folders[0].pk)
        if method in ('GET', 'HEAD'):
            queries = [{}]
            if name in COLLECTION:
                queries += [{'folder': folder}, {'q': SECRET}, {'view': 'shared'}, {'limit': 100}]
            return [('?' + urlencode(query) if query else '', b'', 'application/json') for query in queries]
        if name in ('upload_file', 'upload_file_session'):
            return [('', {'file': SimpleUploadedFile('mine.txt', b'mine')}, MULTIPART_CONTENT)]
        if name == 'delete_api_key':
            return [(f'?id={self.key.pk}', {'key_id': str(self.key.pk)}, MULTIPART_CONTENT)]
        if name == 'generate_api_key':
            return [('', {'keyName': 'mine'}, MULTIPART_CONTENT)]
        if name.endswith('upload_chunk') and method == 'PATCH':
            return [('', b'evil', 'application/offset+octet-stream')]
        payloads = {
            'file_metadata': [{'starred': True, 'display_name': 'pwned'}, {'folder_id': None}],
            'file_folders': [{'name': 'pwned', 'parent_id': folder}, {'name': f'n-{uuid.uuid4().hex}'}],
            'file_folder_detail': [{'name': 'pwned'}, {'parent_id': None}],
            'update_file_sharing': [{'is_public': True}, {'is_public': False}],
        }.get(name)
        if payloads is None:
            payloads = [{'filename': 'mine', 'size_bytes': 4, 'sha256': self.digest}]
        return [('', json.dumps(payload).encode(), 'application/json') for payload in payloads]

    def share_opens(self, stored, mode, query):
        kind = self.kinds[stored.file_id]
        return kind == 'shared' or (kind == 'shared_until' and query == self.tokens(stored, mode)['valid'])

    def tokens(self, stored, mode):
        """Query strings an outsider may try on a share link."""
        def link(file, for_mode, **changes):
            saved = {name: getattr(file, name) for name in changes}
            for name, value in changes.items():
                setattr(file, name, value)
            try:
                return '?' + urlencode({'token': make_share_token(file, for_mode)})
            finally:
                for name, value in saved.items():
                    setattr(file, name, value)
        other = next((f for f in self.files if f.pk != stored.pk), self.own_file)
        return {
            'none': '', 'valid': link(stored, mode),
            'other mode': link(stored, 'view' if mode == 'download' else 'download'),
            'other file': link(other, mode), 'old version': link(stored, mode, share_version=stored.share_version + 1),
            'other expiry': link(stored, mode, public_expires_at=timezone.now() + timedelta(days=9)),
            'garbage': '?token=garbage',
        }


def content(response):
    return b''.join(response.streaming_content) if response.streaming else response.content


@contextmanager
def rolled_back():
    with transaction.atomic():
        yield
        transaction.set_rollback(True)


@pytest.mark.invariant('INV-ACC-001')
class AccessPropertyTests(TestCase):
    def setUp(self):
        self.runtime = TemporaryDirectory()
        self.addCleanup(self.runtime.cleanup)
        config = self.settings(UPLOAD_RESUMABLE_DIR=self.runtime.name, UPLOAD_STAGING_DIR=self.runtime.name,
                               UPLOAD_DISK_MIN_FREE_BYTES=1, UPLOAD_DEDUP_CHECK_ENABLED=True,
                               BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=False)
        config.enable()
        self.addCleanup(config.disable)

        def no_telegram(*args, **kwargs):
            raise AssertionError('an outsider reached Telegram')
        for target, options in {
            'files.views.build_storage_stream_response': {'side_effect': lambda *a, **k: HttpResponse(b'BYTES')},
            'files.views.publish_outbox_entry': {'return_value': None},
            'core.recovery.inspect_copy': {'side_effect': no_telegram},
            'core.recovery.forward_message_via_user_client': {'side_effect': no_telegram},
            'core.recovery.delete_message_via_user_client': {'side_effect': no_telegram},
        }.items():
            mock = patch(target, **options)
            mock.start()
            self.addCleanup(mock.stop)
        self.endpoints = endpoints()

    # -- the endpoint list ----------------------------------------------------
    def test_every_endpoint_is_classified(self):
        self.assertEqual(unclassified(self.endpoints), [], 'decide who may call these and add them to a set above')
        names = {name for name, _route in self.endpoints}
        self.assertEqual(CLASSIFIED - names, set(), 'classified endpoints that no longer exist')
        self.assertEqual({name for name in OBJECT | SHARED | COLLECTION | PLATFORM if name not in ROUTE_RULES}, set())

    def test_a_new_endpoint_fails_until_it_is_classified(self):
        self.assertEqual(unclassified([*self.endpoints, ('export_everything', '/files/export/')]), ['/files/export/'])

    # -- the property ---------------------------------------------------------
    def test_outsiders_see_and_change_nothing(self):
        # Every example already calls every endpoint; more examples vary the account.
        # No shrinking: a failure names the exact call, and each retry costs a full sweep.
        @hsettings(hypothesis_profiles.current(), phases=[Phase.generate],
                   max_examples={'ci': 3, 'nightly': 40}.get(hypothesis_profiles.PROFILE, 2))
        @given(plan=worlds)
        def property_holds(plan):
            self.sweep(plan)
        logging.getLogger('django.request').setLevel(logging.ERROR)  # thousands of expected refusals
        self.addCleanup(logging.getLogger('django.request').setLevel, logging.NOTSET)
        property_holds()

    def sweep(self, plan):
        with rolled_back():
            world = World(plan)
            before = world.snapshot()
            for name, route in self.endpoints:
                if name in OUT_OF_SCOPE:
                    continue
                # Rolled back per endpoint, so what outsiders make for themselves (an
                # upload under the same idempotency key, say) cannot confuse the next one.
                with rolled_back():
                    for path, stored in world.paths(route):
                        for method in ROUTE_RULES[name]:
                            self.attack(world, name, method, path, stored)
                    self.nothing_changed(world, before, route)

    def nothing_changed(self, world, before, route):
        after = world.snapshot()
        for table in before:
            self.assertEqual(after[table], before[table], f'{route} let an outsider change {table}')
        # Nothing an outsider created hangs off the victim's folders.
        self.assertFalse(Folder.objects.exclude(parent=None).exclude(parent__owner=F('owner')).exists(), route)
        self.assertFalse(StoredFile.all_objects.exclude(folder=None).exclude(folder__owner=F('uploader')).exists(), route)

    def attack(self, world, name, method, path, stored):
        callers = dict(world.outsiders)
        by_first_key = re.search(r'/upload/(api/resumable|status|jobs|requests|retry)/', path)
        if by_first_key:
            callers["the victim's other key"] = world.sibling
        mode = name.split('_')[0]
        for who, client in callers.items():
            if name in STAFF_MAY and who.startswith('staff'):
                continue
            requests = ([(query, b'', 'application/json') for query in world.tokens(stored, mode).values()]
                        if name in SHARED else world.bodies(name, method))
            for query, body, content_type in requests:
                if isinstance(body, dict):
                    for item in body.values():
                        if hasattr(item, 'seek'):
                            item.seek(0)
                    body = encode_multipart(BOUNDARY, body)
                response = client.generic(method, path + query, body, content_type=content_type,
                                          HTTP_IDEMPOTENCY_KEY=str(world.request_id), HTTP_UPLOAD_OFFSET='0')
                self.judge(world, name, method, path + query, who, response, stored, mode, query)

    def judge(self, world, name, method, path, who, response, stored, mode, query):
        call = f'{who}: {method} {path} -> {response.status_code}'
        body = content(response)
        if name in SHARED and method == 'GET' and world.share_opens(stored, mode, query):
            if who in ('bad key', 'disabled account') and response.status_code == 401:
                return                          # a bad key is refused before the share is looked at
            self.assertEqual((response.status_code, body), (200, b'BYTES'), call)
            return
        to_login = response.status_code == 302 and '/login' in response.get('Location', '')
        if name in COLLECTION:
            self.assertLess(response.status_code, 500, call)
            for file in world.files:
                self.assertNotIn(file.file_id.encode(), body, call)
        else:
            self.assertTrue(response.status_code in REFUSED or to_login, call)
        for secret in (SECRET, world.digest if name not in COLLECTION else SECRET, 'BYTES', world.key.last_four + '"'):
            self.assertNotIn(secret.encode(), body, f'{call} leaked {secret}')
            self.assertNotIn(secret, str(response.headers) if not to_login else '', f'{call} leaked {secret}')

    # -- the same requests work for the owner -----------------------------------
    def test_the_owner_is_not_refused(self):
        """The sweep above is not passing because everything is refused to everybody."""
        with rolled_back():
            world = World({'files': [('live', False, True), ('trashed', True, False)], 'receipt_mode': 'parallel',
                           'job_status': 'pending'})
            owner = Client(HTTP_X_API_KEY=world.raw_key)
            session = Client()
            session.force_login(world.victim)
            live, trashed = world.files
            for client, path in [
                (owner, f'/files/view/{live.file_id}/'), (owner, f'/files/download/{live.file_id}/'),
                (owner, f'/files/replicas/{live.file_id}/'), (owner, f'/files/upload/status/{world.job.task_id}/'),
                (owner, f'/files/upload/jobs/{world.job.pk}/'), (owner, f'/files/upload/requests/{world.request_id}/'),
                (owner, f'/files/upload/api/resumable/{world.receipts[1].pk}/'),
                (session, f'/files/upload/resumable/{world.receipts[0].pk}/'),
                (world.sibling, f'/files/view/{live.file_id}/'),
            ]:
                self.assertEqual(client.get(path).status_code, 200, path)
            self.assertIn(trashed.file_id.encode(), content(owner.get('/files/trash/')))
            self.assertIn(SECRET.encode(), content(session.get('/files/library/')))
            changed = session.patch(f'/files/metadata/{live.file_id}/', json.dumps({'starred': True}),
                                    content_type='application/json')
            self.assertEqual(changed.status_code, 200, changed.content)
