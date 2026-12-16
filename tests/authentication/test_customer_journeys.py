"""Customer journeys through real routes/session/CSRF and DB.

Only the external provider's copy verification is replaced by a fixture.
"""
import json
from unittest.mock import patch
from django.test import Client, TestCase
from core.models import User, DiningRoom, DiningRoomMember, TelegramChannel, StoredFile, APIKey


class CustomerJourneyTests(TestCase):
    password = 'JourneyCustomer!2026'

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.channel = TelegramChannel.objects.create(name='journey fixture', chat_id='-100909')
        self.room = DiningRoom.objects.create(name='journey', current_channel=self.channel)
        self.client.get('/auth/csrf/')

    def mutate(self, path, data=None, method='post', as_json=False):
        options = {'HTTP_X_CSRFTOKEN': self.client.cookies['csrftoken'].value}
        if as_json:
            options['content_type'] = 'application/json'
            data = json.dumps(data or {})
        return getattr(self.client, method)(path, data or {}, **options)

    def signup(self):
        result = self.mutate('/auth/signup/json/', {'name': 'Journey Customer', 'email': 'journey@example.test',
            'password': self.password, 'confirm_password': self.password})
        self.assertEqual(result.status_code, 200, result.content)
        self.user = User.objects.get(email='journey@example.test')
        return self.user

    def test_signup_login_logout_validation_and_csrf(self):
        payload = {'name': 'Journey Customer', 'email': 'journey@example.test', 'password': self.password,
                   'confirm_password': 'Mismatch!2026'}
        self.assertEqual(self.mutate('/auth/signup/json/', payload).status_code, 400)
        self.assertEqual(User.objects.count(), 0)
        user = self.signup()
        self.assertEqual(DiningRoomMember.objects.get(user=user).dining_room, self.room)
        session = self.client.get('/auth/session/').json()
        self.assertTrue(session['authenticated'])
        self.assertFalse(session['user']['is_superuser'])
        self.assertEqual(self.client.get('/files/library/').json()['files'], [])
        self.assertEqual(self.client.get('/api/v1/ops/users/').status_code, 403)
        self.assertEqual(self.client.post('/auth/settings/profile/', {'full_name': 'No CSRF'}).status_code, 403)
        self.assertEqual(self.mutate('/auth/logout/json/').status_code, 200)
        self.assertFalse(self.client.get('/auth/session/').json()['authenticated'])
        payload['confirm_password'] = self.password
        self.assertEqual(self.mutate('/auth/signup/json/', payload).status_code, 400)
        self.assertEqual(self.mutate('/auth/login/json/', {'email': user.email, 'password': 'wrong'}).status_code, 401)
        self.assertEqual(self.mutate('/auth/login/json/', {'email': user.email, 'password': self.password}).status_code, 200)
        self.assertTrue(self.client.get('/auth/session/').json()['authenticated'])

    def test_search_metadata_share_trash_and_restore_journey(self):
        self.signup()
        file = StoredFile.objects.create(file_id='journey-file', original_filename='original.txt',
            mime_type='text/plain', size_bytes=12, uploader=self.user, channel=self.channel,
            message_id=101, telegram_document_id='fixture-document')
        folder = self.mutate('/files/folders/', {'name': 'Project'}, as_json=True).json()['folder']['id']
        result = self.mutate('/files/metadata/journey-file/', {'display_name': 'Quarterly Report.txt',
            'folder_id': folder, 'starred': True}, method='patch', as_json=True)
        self.assertEqual(result.status_code, 200)
        data = self.client.get('/files/library/', {'q': 'quarterly', 'kind': 'document', 'view': 'starred'}).json()
        self.assertEqual([f['file_id'] for f in data['files']], [file.file_id])
        self.assertEqual(self.client.get('/files/library/', {'q': 'missing'}).json()['files'], [])
        self.assertEqual(self.client.get('/files/library/', {'folder': 'root'}).json()['files'], [])
        shared = self.mutate('/files/share/journey-file/', {'is_public': True, 'expires_in_seconds': 3600}, as_json=True)
        self.assertEqual(shared.status_code, 200)
        self.assertTrue(shared.json()['is_public'])
        self.assertTrue(shared.json()['share_view_url'])
        revoked = self.mutate('/files/share/journey-file/', {'is_public': False}, as_json=True)
        self.assertFalse(revoked.json()['is_public'])
        self.assertEqual(self.mutate('/files/delete/journey-file/session/', method='delete').status_code, 200)
        trash = self.client.get('/files/trash/').json()['files']
        self.assertEqual(trash[0]['display_name'], 'Quarterly Report.txt')
        self.assertEqual(self.client.get('/files/library/', {'q': 'quarterly'}).json()['files'], [])
        with patch('core.recovery.inspect_copy', return_value={'size': 12, 'document_id': 'fixture-document'}):
            restored = self.mutate('/files/restore/journey-file/')
        self.assertEqual(restored.status_code, 200, restored.content)
        self.assertFalse(restored.json()['is_public'])
        self.assertEqual(self.client.get('/files/trash/').json()['files'], [])
        self.assertEqual(self.client.get('/files/library/', {'q': 'quarterly'}).json()['files'][0]['display_name'], 'Quarterly Report.txt')

    def test_api_key_create_use_and_revoke(self):
        self.signup()
        result = self.mutate('/api-key/generate/', {'keyName': 'Journey key'})
        self.assertEqual(result.status_code, 200)
        raw, key_id = result.json()['key'], result.json()['id']
        self.assertEqual(APIKey.authenticate(raw).user_id, self.user.pk)
        self.assertNotIn(raw, self.client.get('/api-keys/json/').content.decode())
        sdk = Client()
        self.assertEqual(sdk.get('/files/list/', HTTP_X_API_KEY=raw).status_code, 200)
        self.assertEqual(self.mutate(f'/api-key/delete/?id={key_id}', method='delete').status_code, 200)
        self.assertEqual(sdk.get('/files/list/', HTTP_X_API_KEY=raw).status_code, 401)
        self.assertIsNone(APIKey.authenticate(raw))

    def test_settings_profile_preferences_password_and_login(self):
        self.signup()
        self.assertEqual(self.mutate('/auth/settings/profile/', {'full_name': 'Changed', 'email': 'invalid-address'}).status_code, 400)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'journey@example.test')
        self.assertEqual(self.mutate('/auth/settings/profile/', {'full_name': 'Changed Customer', 'email': self.user.email}).status_code, 200)
        self.assertEqual(self.client.get('/auth/session/').json()['user']['full_name'], 'Changed Customer')
        self.assertEqual(self.mutate('/auth/settings/preferences/', {'theme': 'dark', 'email_notifications': 'false', 'reduced_motion': 'true'}).status_code, 200)
        prefs = self.client.get('/auth/session/').json()['preferences']
        self.assertEqual(prefs, {'theme': 'dark', 'email_notifications': False, 'reduced_motion': True})
        self.assertEqual(self.mutate('/auth/settings/password/', {'current_password': 'wrong', 'new_password': self.password, 'confirm_password': self.password}).status_code, 400)
        new_password = 'ChangedCustomer!2026'
        self.assertEqual(self.mutate('/auth/settings/password/', {'current_password': self.password, 'new_password': new_password, 'confirm_password': new_password}).status_code, 200)
        self.assertTrue(self.client.get('/auth/session/').json()['authenticated'])
        self.mutate('/auth/logout/json/')
        self.assertEqual(self.mutate('/auth/login/json/', {'email': self.user.email, 'password': self.password}).status_code, 401)
        self.assertEqual(self.mutate('/auth/login/json/', {'email': self.user.email, 'password': new_password}).status_code, 200)

    def test_signup_rejects_malformed_email_without_creating_account(self):
        result = self.mutate('/auth/signup/json/', {'name': 'Journey Customer', 'email': 'invalid-address',
            'password': self.password, 'confirm_password': self.password})
        self.assertEqual(result.status_code, 400)
        self.assertEqual(User.objects.count(), 0)

    def test_session_revocation_is_account_scoped_and_keeps_current_session(self):
        self.signup()
        other_session = Client()
        other_session.force_login(self.user)
        foreign = User.objects.create_user('foreign@example.test', email='foreign@example.test')
        foreign_session = Client()
        foreign_session.force_login(foreign)
        listed = self.client.get('/auth/settings/json/').json()['sessions']
        self.assertEqual(len(listed), 2)
        current_id = next(row['session_key'] for row in listed if row['is_current'])
        other_id = next(row['session_key'] for row in listed if not row['is_current'])
        foreign_id = foreign_session.get('/auth/settings/json/').json()['sessions'][0]['session_key']
        self.assertEqual(self.mutate('/auth/settings/sessions/revoke/', {'session_key': foreign_id}).status_code, 404)
        self.assertEqual(self.mutate('/auth/settings/sessions/revoke/', {'session_key': current_id}).status_code, 400)
        self.assertEqual(self.mutate('/auth/settings/sessions/revoke/', {'session_key': other_id}).status_code, 200)
        self.assertFalse(other_session.get('/auth/session/').json()['authenticated'])
        self.assertTrue(foreign_session.get('/auth/session/').json()['authenticated'])
        self.assertTrue(self.client.get('/auth/session/').json()['authenticated'])
