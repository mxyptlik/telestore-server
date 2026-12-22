"""Adversarial checks of seed rules (INV-ACC-001, INV-SHR-001, INV-OBS-001, INV-OPS-001).

The access sweep discovers every file endpoint from the URL configuration, so a
new endpoint is attacked automatically the day it is added.
"""
import json
import uuid
from datetime import timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from unittest.mock import patch

import pytest
from django.conf import settings
from django.test import Client, TestCase
from django.urls import URLPattern, get_resolver
from django.utils import timezone

from core.models import (APIKey, DiningRoom, DiningRoomMember, StoredFile, TelegramChannel, UploadAttempt,
                         UploadJob, User)
from tests.support.receipts import ReceiptHarness

METHODS = ('get', 'post', 'patch', 'put', 'delete')
# 400 counts as refused: the snapshot check below proves nothing changed, and the
# body check proves nothing leaked.
DENIED = {400, 401, 403, 404, 405}
# Bodies valid for different endpoints, so validation does not hide the ownership check.
BODIES = ({'is_public': True}, {'starred': True, 'display_name': 'pwned'})


def file_routes():
    """Every route under /files/ that takes a file id (discovered, not hand-listed)."""
    routes = []

    def walk(patterns, prefix):
        for entry in patterns:
            if isinstance(entry, URLPattern):
                route = prefix + str(entry.pattern)
                if '<str:file_id>' in route:
                    routes.append(route)
            else:
                walk(entry.url_patterns, prefix + str(entry.pattern))
    walk(get_resolver().url_patterns, '/')
    return sorted(set(routes))


def body_of(response):
    return b''.join(response.streaming_content) if response.streaming else response.content


def fill(route, file_id):
    return route.replace('<str:file_id>', file_id).replace('<int:replica_id>', '1')


@pytest.mark.invariant('INV-ACC-001')
class AccessSweepTests(TestCase):
    def setUp(self):
        self.channel = TelegramChannel.objects.create(name='acc', chat_id='-1003131')
        self.owner = User.objects.create_user('acc-owner', password='pw')
        self.intruder = User.objects.create_user('acc-intruder', password='pw')
        for user in (self.owner, self.intruder):
            room = DiningRoom.objects.create(name=f'room-{user.username}', current_channel=self.channel)
            DiningRoomMember.objects.create(user=user, dining_room=room)
        self.owner_key = APIKey.generate_key()
        APIKey.objects.create(user=self.owner, key=self.owner_key)
        self.intruder_key = APIKey.generate_key()
        APIKey.objects.create(user=self.intruder, key=self.intruder_key)
        self.files = [
            StoredFile.objects.create(file_id='acc-private', message_id=11, uploader=self.owner, channel=self.channel,
                                      original_filename='private.txt', mime_type='text/plain', size_bytes=7),
            StoredFile.all_objects.create(file_id='acc-trashed', message_id=12, uploader=self.owner,
                                          channel=self.channel, original_filename='trashed.txt',
                                          mime_type='text/plain', size_bytes=7, deleted_at=timezone.now(),
                                          recoverable_until=timezone.now() + timedelta(days=60)),
        ]

    def snapshot(self):
        return list(StoredFile.all_objects.filter(uploader=self.owner).order_by('pk').values())

    def test_discovery_finds_the_file_endpoints(self):
        routes = file_routes()
        for expected in ('/files/download/<str:file_id>/', '/files/share/<str:file_id>/',
                         '/files/delete/<str:file_id>/', '/files/restore/<str:file_id>/'):
            self.assertIn(expected, routes)
        self.assertGreaterEqual(len(routes), 10)

    def test_another_user_can_do_nothing_to_a_private_or_trashed_file(self):
        before = self.snapshot()
        intruders = {'session': Client(), 'api_key': Client(HTTP_X_API_KEY=self.intruder_key),
                     'anonymous': Client()}
        intruders['session'].force_login(self.intruder)
        tried = 0
        with patch('files.views.build_storage_stream_response', side_effect=AssertionError('bytes served')):
            for stored in self.files:
                for route in file_routes():
                    for method, payload in [(m, p) for m in METHODS for p in BODIES]:
                        for name, client in intruders.items():
                            path = fill(route, stored.file_id)
                            body = b'' if method == 'get' else json.dumps(payload).encode()
                            response = client.generic(method.upper(), path, body, content_type='application/json')
                            tried += 1
                            denied = response.status_code in DENIED or (
                                response.status_code == 302 and '/login' in response.get('Location', ''))
                            self.assertTrue(denied, f'{response.status_code}: {name} {method.upper()} {path}')
                            self.assertNotIn(stored.original_filename.encode(), body_of(response),
                                             f'{name} {method.upper()} {path} leaked metadata')
        self.assertEqual(self.snapshot(), before)
        self.assertGreater(tried, 100)

    def test_listings_never_include_another_users_files(self):
        client = Client(HTTP_X_API_KEY=self.intruder_key)
        for path in ('/files/list/', '/files/trash/', '/files/library/', '/files/uploaded/json/'):
            response = client.get(path)
            if response.status_code == 200:
                self.assertNotIn(b'acc-private', body_of(response), path)
                self.assertNotIn(b'acc-trashed', body_of(response), path)

    def test_the_owner_can_reach_the_file(self):
        """Sanity: the sweep is not vacuous - the same requests succeed for the owner."""
        client = Client(HTTP_X_API_KEY=self.owner_key)
        self.assertIn(b'acc-private', body_of(client.get('/files/list/')))
        self.assertIn(b'acc-trashed', body_of(client.get('/files/trash/')))
        with patch('files.views.build_storage_stream_response',
                   side_effect=lambda *a, **k: __import__('django.http').http.HttpResponse(b'bytes')):
            self.assertEqual(client.get('/files/download/acc-private/').status_code, 200)

    def test_an_api_key_sees_only_the_receipts_it_created(self):
        harness = ReceiptHarness(self, username='acc-receipts')
        first, second = APIKey.generate_key(), APIKey.generate_key()
        APIKey.objects.create(user=harness.user, key=first)
        APIKey.objects.create(user=harness.user, key=second)
        data = b'receipt!'
        body = {'filename': 'r.bin', 'size_bytes': len(data), 'mime_type': 'application/octet-stream',
                'sha256': __import__('hashlib').sha256(data).hexdigest()}
        created = Client().post('/files/upload/api/resumable/', json.dumps(body), content_type='application/json',
                                HTTP_X_API_KEY=first, HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
        self.assertEqual(created.status_code, 201, created.content)
        receipt = created.json()['upload_id']
        path = f'/files/upload/api/resumable/{receipt}/'
        for key in (second, self.intruder_key):
            client = Client(HTTP_X_API_KEY=key)
            self.assertEqual(client.head(path).status_code, 404)
            self.assertEqual(client.patch(path, data=data, content_type='application/offset+octet-stream',
                                          HTTP_UPLOAD_OFFSET='0').status_code, 404)
            self.assertEqual(client.post(path + 'complete/').status_code, 404)
        self.assertIn(Client(HTTP_X_API_KEY=first).head(path).status_code, (200, 204))


@pytest.mark.invariant('INV-SHR-001')
class ShareLinkTests(TestCase):
    def setUp(self):
        channel = TelegramChannel.objects.create(name='shr', chat_id='-1003232')
        self.owner = User.objects.create_user('shr-owner')
        self.key = APIKey.generate_key()
        APIKey.objects.create(user=self.owner, key=self.key)
        self.file = StoredFile.objects.create(file_id='shr-file', message_id=21, uploader=self.owner,
                                              channel=channel, original_filename='s.txt', mime_type='text/plain',
                                              size_bytes=5)
        self.owner_client = Client(HTTP_X_API_KEY=self.key)
        self.served = patch('files.views.build_storage_stream_response',
                            side_effect=lambda *a, **k: __import__('django.http').http.HttpResponse(b'bytes'))
        self.served.start()
        self.addCleanup(self.served.stop)

    def share(self, **body):
        response = self.owner_client.post('/files/share/shr-file/', json.dumps({'is_public': True, **body}),
                                          content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def unshare(self):
        response = self.owner_client.post('/files/share/shr-file/', json.dumps({'is_public': False}),
                                          content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)

    def opens(self, url):
        return Client().get(url.replace('http://testserver', '')).status_code == 200

    def test_public_link_stops_when_the_file_is_made_private_or_trashed(self):
        links = self.share()
        url = links['share_view_url']
        self.assertTrue(self.opens(url))
        self.unshare()
        self.assertFalse(self.opens(url))
        links = self.share()
        self.client.force_login(self.owner)
        self.assertEqual(self.owner_client.delete('/files/delete/shr-file/').status_code, 200)
        self.assertFalse(self.opens(url))

    def test_expiring_link_needs_its_token_and_dies_at_expiry(self):
        links = self.share(expires_in_seconds=60)
        url = links['share_view_url']
        self.assertIn('token=', url)
        self.assertTrue(self.opens(url))
        self.assertFalse(self.opens(url.split('?')[0]))  # no token
        self.assertFalse(self.opens(url[:-3] + 'abc'))  # tampered token
        later = timezone.now() + timedelta(seconds=61)
        with patch('django.utils.timezone.now', return_value=later):
            self.assertFalse(self.opens(url))

    def test_reissuing_an_expiry_invalidates_the_previous_link(self):
        old = self.share(expires_in_seconds=600)
        old_url = old['share_view_url']
        new = self.share(expires_in_seconds=1200)
        new_url = new['share_view_url']
        self.assertFalse(self.opens(old_url))
        self.assertTrue(self.opens(new_url))

    def test_a_revoked_link_stays_dead_after_resharing_with_the_same_expiry(self):
        expires_at = (timezone.now() + timedelta(hours=1)).replace(microsecond=0).isoformat()
        links = self.share(expires_at=expires_at)
        url = links['share_view_url']
        self.unshare()  # the owner revokes the link
        self.share(expires_at=expires_at)  # later shares again, same expiry
        self.assertFalse(self.opens(url))

    def test_a_link_stays_dead_after_the_expiry_is_changed_and_changed_back(self):
        first = (timezone.now() + timedelta(hours=1)).replace(microsecond=0).isoformat()
        second = (timezone.now() + timedelta(hours=2)).replace(microsecond=0).isoformat()
        url = self.share(expires_at=first)['share_view_url']
        self.share(expires_at=second)
        self.share(expires_at=first)
        self.assertFalse(self.opens(url))

    def test_repeating_the_same_share_keeps_existing_links_working(self):
        expires_at = (timezone.now() + timedelta(hours=1)).replace(microsecond=0).isoformat()
        url = self.share(expires_at=expires_at)['share_view_url']
        self.share(expires_at=expires_at)
        self.assertTrue(self.opens(url))


def _walk_metrics(value, path='$'):
    if isinstance(value, dict):
        if 'status' in value:
            yield path, value
        for key, item in value.items():
            yield from _walk_metrics(item, f'{path}.{key}')
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk_metrics(item, f'{path}[{index}]')


@pytest.mark.invariant('INV-OBS-001')
class NotCollectedTests(TestCase):
    ENDPOINTS = ('analytics/overview/', 'analytics/timeseries/?metric=requests', 'analytics/timeseries/',
                 'uploads/summary/', 'downloads/summary/', 'services/', 'users/')

    def setUp(self):
        self.owner = User.objects.create_user('obs-owner', is_superuser=True, is_staff=True)
        self.client.force_login(self.owner)

    def collect(self):
        found = []
        for endpoint in self.ENDPOINTS:
            response = self.client.get('/api/v1/ops/' + endpoint)
            if response.status_code != 200:
                continue
            found.extend((endpoint + path, item) for path, item in _walk_metrics(response.json()))
        return found

    def test_metrics_without_collection_are_null_never_zero_or_healthy(self):
        found = self.collect()
        not_collected = [(path, item) for path, item in found if item.get('status') == 'not_collected']
        self.assertGreater(len(not_collected), 5)  # with no collectors running, many metrics are uncollected
        for path, item in not_collected:
            self.assertIsNone(item.get('value'), path)
        healthy = {item['name']: item for _path, item in found if item.get('status') == 'healthy'}
        # Only components with direct evidence from this very request may claim health;
        # nothing reports workers, queues, broker or Telegram healthy without a probe.
        self.assertEqual(set(healthy), {'Application', 'Database'})
        self.assertTrue(all(item['observed_at'] for item in healthy.values()))

    def test_a_metric_becomes_available_once_its_collector_has_run(self):
        from operations.models import CollectionCoverage
        key = 'analytics/overview/$.metrics.processed_files'
        # The platform collector starts with the first request, so it has not covered
        # the whole window: the metric must say so rather than claim a full count.
        overview = dict(self.collect())
        self.assertIn(overview[key]['status'], ('not_collected', 'partial'))
        CollectionCoverage.objects.update_or_create(
            name='platform', defaults={'started_at': timezone.now() - timedelta(days=400)})
        overview = dict(self.collect())
        self.assertEqual((overview[key]['status'], overview[key]['value']), ('available', 0))


@pytest.mark.invariant('INV-OPS-001')
class OwnerCommandReceiptTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('ops-owner', is_superuser=True, is_staff=True)
        customer = User.objects.create_user('ops-customer')
        channel = TelegramChannel.objects.create(name='ops', chat_id='-1003333')
        Path(settings.UPLOAD_STAGING_DIR).mkdir(parents=True, exist_ok=True)
        staged = NamedTemporaryFile(dir=settings.UPLOAD_STAGING_DIR, delete=False)
        staged.write(b'x' * 10)
        staged.close()
        self.addCleanup(lambda: Path(staged.name).unlink(missing_ok=True))
        self.job = UploadJob.objects.create(user=customer, channel=channel, original_filename='r.txt',
                                            mime_type='text/plain', size_bytes=10, staged_path=staged.name,
                                            status='failed', phase='failed')
        attempt = UploadAttempt.objects.create(upload_job=self.job, attempt_number=1,
                                               outcome=UploadAttempt.OUTCOME_CONFIRMED_FAILURE,
                                               finished_at=timezone.now())
        self.job.current_attempt = attempt
        self.job.save(update_fields=['current_attempt'])
        self.client.force_login(self.owner)

    def post(self, route, payload):
        return self.client.post('/api/v1/ops/' + route, json.dumps(payload), content_type='application/json')

    def test_receipt_is_durable_before_the_effect_and_execution_is_at_most_once_per_key(self):
        from core.models import DispatchOutbox
        from operations.models import CommandReceipt
        version = self.job.state_version
        preview = self.post('commands/retry/preview/', {'job_id': self.job.pk, 'state_version': version,
                                                        'reason': 'provider recovered'})
        self.assertEqual(preview.status_code, 200, preview.content)
        receipt = CommandReceipt.objects.get()
        # Recorded before anything happened to the job.
        self.assertEqual((receipt.actor_id, receipt.reason, receipt.expected_version),
                         (self.owner.pk, 'provider recovered', version))
        self.job.refresh_from_db()
        self.assertEqual((self.job.status, self.job.state_version), ('failed', version))
        self.assertFalse(DispatchOutbox.objects.exists())
        key = str(uuid.uuid4())
        first = self.post('commands/retry/execute/', {'preview_id': str(receipt.pk), 'idempotency_key': key})
        replay = self.post('commands/retry/execute/', {'preview_id': str(receipt.pk), 'idempotency_key': key})
        other = self.post('commands/retry/execute/', {'preview_id': str(receipt.pk),
                                                      'idempotency_key': str(uuid.uuid4())})
        self.assertEqual((first.status_code, replay.status_code), (202, 202), (first.content, replay.content))
        self.assertEqual(first.json()['command']['id'], replay.json()['command']['id'])
        self.assertEqual(other.status_code, 409)
        self.assertEqual(DispatchOutbox.objects.count(), 1)
        self.assertEqual(self.job.attempts.count(), 2)
        receipt.refresh_from_db()
        self.assertEqual((receipt.status, receipt.idempotency_key), ('accepted', key))
