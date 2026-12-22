"""Optional duplicate pre-check (UPLOAD_DEDUP_CHECK_ENABLED, default off)."""
import hashlib
import json

from django.conf import settings
from django.test import TestCase, override_settings

from core.models import APIKey, StagedObject, StoredFile, TelegramChannel, UploadJob, User

DATA = b'already stored bytes'
DIGEST = hashlib.sha256(DATA).hexdigest()
SESSION_URL = '/files/upload/dedup-check/'
API_URL = '/files/upload/api/dedup-check/'


class DedupCheckTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='dedup-owner', email='dedup-owner@example.test')
        self.other = User.objects.create_user(username='dedup-other', email='dedup-other@example.test')
        self.channel = TelegramChannel.objects.create(name='dedup', chat_id='-1001234')
        self.raw = APIKey.generate_key()
        self.key = APIKey.objects.create(user=self.user, key=self.raw)
        self.second_raw = APIKey.generate_key()
        APIKey.objects.create(user=self.user, key=self.second_raw)

    def stored(self, *, owner=None, data=DATA, status=UploadJob.STATUS_SUCCESS, file_id='existing', api_key=None, digest=None):
        owner = owner or self.user
        stored = StoredFile.objects.create(file_id=file_id, uploader=owner, channel=self.channel, api_key=api_key,
                                           original_filename='report.pdf', size_bytes=len(data))
        job = UploadJob.objects.create(user=owner, api_key=api_key, channel=self.channel, stored_file=stored,
                                       size_bytes=len(data), status=status)
        job.staged_object = StagedObject.objects.create(
            upload_job=job, backend_kind='filesystem', backend_alias='default', object_key=f'{file_id}.bin',
            expected_size_bytes=len(data), actual_size_bytes=len(data),
            sha256=digest if digest is not None else hashlib.sha256(data).hexdigest(), state=StagedObject.STATE_READY)
        job.save(update_fields=['staged_object'])
        return stored

    def check(self, body=None, *, api=False, key=None):
        payload = json.dumps(body if body is not None else {'sha256': DIGEST, 'size_bytes': len(DATA)})
        if api:
            return self.client.post(API_URL, payload, content_type='application/json', HTTP_X_API_KEY=key or self.raw)
        return self.client.post(SESSION_URL, payload, content_type='application/json')

    def test_flag_defaults_off_and_endpoint_refuses(self):
        self.assertFalse(settings.UPLOAD_DEDUP_CHECK_ENABLED)
        self.client.force_login(self.user)
        self.stored()
        response = self.check()
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()['code'], 'dedup_check_disabled')
        self.assertFalse(self.client.get('/auth/session/').json()['upload_dedup_check'])

    @override_settings(UPLOAD_DEDUP_CHECK_ENABLED=True)
    def test_session_hit_and_miss(self):
        self.client.force_login(self.user)
        self.assertTrue(self.client.get('/auth/session/').json()['upload_dedup_check'])
        self.assertEqual(self.check().json(), {'exists': False})
        self.stored()
        self.assertEqual(self.check().json(), {'exists': True, 'file_id': 'existing', 'filename': 'report.pdf', 'size_bytes': len(DATA)})
        # Same digest with a different size never matches.
        self.assertEqual(self.check({'sha256': DIGEST, 'size_bytes': len(DATA) + 1}).json(), {'exists': False})

    @override_settings(UPLOAD_DEDUP_CHECK_ENABLED=True)
    def test_only_live_successful_files_of_the_same_owner_match(self):
        self.client.force_login(self.user)
        self.stored(owner=self.other, file_id='someone-else')
        self.stored(file_id='failed', status=UploadJob.STATUS_FAILED)
        self.assertEqual(self.check().json(), {'exists': False})
        trashed = self.stored(file_id='trashed')
        trashed.delete()  # soft delete moves it to trash
        self.assertEqual(self.check().json(), {'exists': False})
        self.stored(file_id='unverified', digest='')
        self.assertEqual(self.check().json(), {'exists': False})

    @override_settings(UPLOAD_DEDUP_CHECK_ENABLED=True)
    def test_check_never_creates_or_links_files(self):
        self.client.force_login(self.user)
        self.stored()
        before = (StoredFile.all_objects.count(), UploadJob.objects.count())
        self.check()
        self.assertEqual((StoredFile.all_objects.count(), UploadJob.objects.count()), before)

    @override_settings(UPLOAD_DEDUP_CHECK_ENABLED=True)
    def test_validation(self):
        self.client.force_login(self.user)
        for body in ({'sha256': 'abc', 'size_bytes': 3}, {'sha256': DIGEST}, {'sha256': DIGEST, 'size_bytes': '3'},
                     {'sha256': DIGEST, 'size_bytes': 0}, []):
            self.assertEqual(self.check(body).status_code, 400, body)
        response = self.client.post(SESSION_URL, 'not json', content_type='application/json')
        self.assertEqual(response.status_code, 400)

    @override_settings(UPLOAD_DEDUP_CHECK_ENABLED=True)
    def test_requires_login(self):
        self.assertIn(self.check().status_code, {302, 401, 403})

    @override_settings(UPLOAD_DEDUP_CHECK_ENABLED=True)
    def test_api_key_sees_only_its_own_uploads(self):
        self.stored(file_id='by-key', api_key=self.key)
        self.assertEqual(self.check(api=True).json()['file_id'], 'by-key')
        self.assertEqual(self.check(api=True, key=self.second_raw).json(), {'exists': False})
        self.assertEqual(self.check(api=True, key='bad').status_code, 401)

    @override_settings(UPLOAD_DEDUP_CHECK_ENABLED=True, FEATURE_FLAGS={'dashboard_uploads': False, 'api_uploads': False})
    def test_upload_feature_switches_also_close_the_check(self):
        self.client.force_login(self.user)
        self.stored(api_key=self.key)
        self.assertNotEqual(self.check().status_code, 200)
        self.assertNotEqual(self.check(api=True).status_code, 200)
