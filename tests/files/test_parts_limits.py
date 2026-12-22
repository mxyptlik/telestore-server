"""Flag, rollout list, size limits and quota for split uploads."""
import json

from django.test import TestCase, override_settings

from core.models import ResumableUpload, StoredFile
from tests.files.parts_support import SESSION_ROOT, SplitFixture

GIB = 1024 ** 3


class SplitLimitTests(SplitFixture, TestCase):
    part_size = GIB
    def create_size(self, size, **extra):
        body = {'filename': 'huge.bin', 'size_bytes': size, 'mime_type': 'application/octet-stream',
                'parallel': True, **extra}
        return self.client.post(SESSION_ROOT, json.dumps(body), content_type='application/json')

    def test_flag_off_keeps_the_old_behaviour(self):
        with override_settings(FEATURE_FLAGS={'split_uploads': False}, UPLOAD_MAX_FILE_BYTES=2 * GIB):
            body = self.create_size(100, split=True).json()
            self.assertEqual(body['chunk_mode'], 'parallel')
            self.assertNotIn('part_size', body)
            self.assertEqual(self.create_size(3 * GIB).status_code, 400)

    def test_flag_on_accepts_files_beyond_one_message_up_to_the_limit(self):
        with override_settings(UPLOAD_USER_ACTIVE_BYTES=10 * GIB):
            body = self.create_size(3 * GIB).json()
        self.assertEqual(body['chunk_mode'], 'split')
        self.assertEqual(body['part_count'], 3)
        rejected = self.create_size(50 * GIB + 1)
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(rejected.json()['max_file_bytes'], 50 * GIB)

    def test_a_split_receipt_only_reserves_its_window(self):
        with override_settings(UPLOAD_USER_ACTIVE_BYTES=1000, UPLOAD_PART_SIZE_BYTES=100, UPLOAD_PART_WINDOW=2):
            self.assertEqual(self.create_size(5000, split=True).status_code, 201)
            self.assertEqual(self.create_size(5000, split=True).status_code, 201)

    def test_rollout_list_limits_split_to_named_accounts(self):
        with override_settings(UPLOAD_SPLIT_USERS='superusers'):
            self.assertEqual(self.create_size(100, split=True).json()['chunk_mode'], 'parallel')
            self.user.is_superuser = True
            self.user.save()
            self.assertEqual(self.create_size(100, split=True).json()['chunk_mode'], 'split')
        with override_settings(UPLOAD_SPLIT_USERS='someone-else, split-owner'):
            self.assertEqual(self.create_size(100, split=True).json()['chunk_mode'], 'split')

    def test_session_advertises_the_account_limit_and_split_capability(self):
        body = self.client.get('/auth/session/').json()
        self.assertEqual(body['upload_max_file_bytes'], 50 * GIB)
        self.assertEqual(body['upload_split'], {'enabled': True, 'part_size': GIB, 'part_window': 2,
                                                'quota_bytes': None})
        with override_settings(FEATURE_FLAGS={'split_uploads': False}, UPLOAD_MAX_FILE_BYTES=2 * GIB):
            body = self.client.get('/auth/session/').json()
        self.assertEqual(body['upload_max_file_bytes'], 2 * GIB)
        self.assertFalse(body['upload_split']['enabled'])

    def test_quota_counts_live_and_trashed_files_and_open_receipts(self):
        StoredFile.objects.create(file_id='BQAD-q', message_id=1, original_filename='q', size_bytes=600,
                                  uploader=self.user, channel=self.channel)
        with override_settings(UPLOAD_USER_QUOTA_BYTES=1000):
            self.assertEqual(self.create_size(300).status_code, 201)
            rejected = self.create_size(200)
            self.assertEqual(rejected.status_code, 413)
            self.assertEqual(rejected.json()['code'], 'storage_quota_exceeded')
            usage = self.client.get('/dashboard/usage/json/').json()['summary']
        self.assertEqual((usage['quota_bytes'], usage['quota_used_bytes']), (1000, 600))
        self.assertEqual(ResumableUpload.objects.count(), 1)
