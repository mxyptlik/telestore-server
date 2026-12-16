from datetime import timedelta

from django.test import Client, TestCase
from django.utils import timezone

from core.models import StoredFile, TelegramChannel, User


class PersonalUsageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='usage', password='pass')
        self.other = User.objects.create_user(username='other', password='pass')
        self.channel = TelegramChannel.objects.create(name='Usage', chat_id='-10001')
        self.client.force_login(self.user)

    def file(self, name, **fields):
        return StoredFile.objects.create(file_id=name, original_filename=name,
            size_bytes=123, mime_type='text/plain', channel=self.channel,
            uploader=fields.pop('uploader', self.user), **fields)

    def test_requires_session_and_get(self):
        self.assertEqual(Client().get('/dashboard/usage/json/').status_code, 302)
        self.assertEqual(self.client.post('/dashboard/usage/json/').status_code, 405)

    def test_empty_usage_is_zero_not_sample_data(self):
        response = self.client.get('/dashboard/usage/json/')
        data = response.json()
        self.assertEqual(data['summary'], dict(file_count=0, used_bytes=0, added_today=0, added_week=0, added_month=0))
        self.assertEqual(len(data['daily']), 30)
        self.assertEqual(sum(day['count'] for day in data['daily']), 0)
        self.assertEqual(data['file_types'], [])
        self.assertEqual(data['recent'], [])
        self.assertEqual(response['Cache-Control'], 'private, no-store')

    def test_owner_scope_trash_exclusion_dates_and_display_name(self):
        self.file('foreign', uploader=self.other)
        self.file('trashed', deleted_at=timezone.now())
        self.file('recent', display_name='Renamed.txt')
        old = self.file('older')
        timestamp = timezone.now() - timedelta(days=40)
        StoredFile.objects.filter(pk=old.pk).update(created_at=timestamp)
        data = self.client.get('/dashboard/usage/json/').json()
        self.assertEqual(data['summary'], dict(file_count=2, used_bytes=246, added_today=1, added_week=1, added_month=1))
        self.assertEqual(sum(day['count'] for day in data['daily']), 1)
        self.assertEqual(data['recent'][0]['name'], 'Renamed.txt')
        self.assertIsNone(data['recent'][0]['source'])
        self.assertEqual(data['file_types'], [{'label': 'text/plain', 'count': 2}])

    def test_daily_buckets_include_full_first_calendar_day(self):
        from datetime import datetime, timezone as dt_timezone
        from unittest.mock import patch
        now = datetime(2026, 10, 21, 20, tzinfo=dt_timezone.utc)
        first = self.file('first')
        StoredFile.objects.filter(pk=first.pk).update(created_at=now.replace(hour=1) - timedelta(days=29))
        with patch('core.usage.timezone.now', return_value=now):
            data = self.client.get('/dashboard/usage/json/').json()
        self.assertEqual(data['daily'][0], {'date': '2026-09-22', 'count': 1})

    def test_types_include_other_instead_of_dropping_files(self):
        for number in range(8):
            item = self.file(str(number))
            item.mime_type = f'application/type{number}'
            item.save(update_fields=['mime_type'])
        types = self.client.get('/dashboard/usage/json/').json()['file_types']
        self.assertEqual(len(types), 6)
        self.assertEqual(types[-1], {'label': 'Other', 'count': 3})
        self.assertEqual(sum(item['count'] for item in types), 8)
