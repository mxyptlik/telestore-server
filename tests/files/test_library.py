import json
from datetime import timedelta

from django.test import Client, TestCase
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from core.models import Folder, StoredFile, TelegramChannel, User


class LibraryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='owner', password='pass')
        self.other = User.objects.create_user(username='other', password='pass')
        self.channel = TelegramChannel.objects.create(name='channel', chat_id='-1000')
        self.client.force_login(self.user)

    def file(self, identifier, **kwargs):
        return StoredFile.objects.create(file_id=identifier, uploader=self.user,
            original_filename=identifier + '.txt', mime_type='text/plain', size_bytes=123,
            channel=self.channel, **kwargs)

    def mutate(self, url, data, method='patch'):
        return getattr(self.client, method)(url, json.dumps(data), content_type='application/json')

    def test_folder_page_continues(self):
        for name in ('A', 'B'):
            Folder.objects.create(owner=self.user, name=name)
        first = self.client.get('/files/folders/', {'limit': 1}).json()
        second = self.client.get('/files/folders/', {'limit': 1, 'cursor': first['next_cursor']}).json()
        self.assertEqual([first['folders'][0]['name'], second['folders'][0]['name']], ['A', 'B'])
        self.assertFalse(second['has_more'])

    def test_requires_session_and_csrf(self):
        self.assertEqual(Client().get('/files/library/').status_code, 401)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post('/files/folders/', '{}', content_type='application/json').status_code, 403)

    def test_root_folder_and_owner_isolation(self):
        folder = Folder.objects.create(owner=self.user, name='Projects')
        self.file('root')
        self.file('nested', folder=folder)
        foreign = self.file('foreign')
        foreign.uploader = self.other
        foreign.save()
        response = self.client.get('/files/library/?folder=root').json()
        self.assertEqual([f['file_id'] for f in response['files']], ['root'])
        self.assertEqual(response['folders'][0]['file_count'], 1)
        self.assertEqual(response['storage_summary'], {'file_count': 2, 'used_bytes': 246})
        response = self.client.get('/files/library/', {'folder': folder.pk}).json()
        self.assertEqual(response['breadcrumbs'][0]['name'], 'Projects')
        self.assertEqual(response['files'][0]['file_id'], 'nested')
        other_folder = Folder.objects.create(owner=self.other, name='Secret')
        self.assertEqual(self.client.get('/files/library/', {'folder': other_folder.pk}).status_code, 404)
        self.assertEqual(self.mutate('/files/metadata/foreign/', {'starred': True}).status_code, 404)

    def test_cursor_pagination_binds_scope_and_owner(self):
        for n in range(7):
            self.file(f'file{n}')
        first = self.client.get('/files/library/', {'limit': 3, 'sort': 'name'}).json()
        second = self.client.get('/files/library/', {'limit': 3, 'sort': 'name', 'cursor': first['next_cursor']}).json()
        third = self.client.get('/files/library/', {'limit': 3, 'sort': 'name', 'cursor': second['next_cursor']}).json()
        files = first['files'] + second['files'] + third['files']
        self.assertEqual([f['file_id'] for f in files], [f'file{n}' for n in range(7)])
        self.assertFalse(third['has_more'])
        self.assertEqual(self.client.get('/files/library/', {'limit': 3, 'sort': 'name', 'q': 'x', 'cursor': first['next_cursor']}).status_code, 400)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get('/files/library/', {'limit': 3, 'sort': 'name', 'cursor': first['next_cursor']}).status_code, 400)

    def test_modified_cursor_ties_and_new_insert(self):
        timestamp = timezone.now() - timedelta(minutes=1)
        for n in range(5):
            self.file(f'file{n}')
        StoredFile.objects.update(updated_at=timestamp)
        first = self.client.get('/files/library/', {'limit': 2}).json()
        self.file('inserted')
        seen = [f['file_id'] for f in first['files']]
        cursor = first['next_cursor']
        while cursor:
            result = self.client.get('/files/library/', {'limit': 2, 'cursor': cursor}).json()
            seen.extend(f['file_id'] for f in result['files'])
            cursor = result['next_cursor']
        self.assertEqual(len(seen), 5)
        self.assertEqual(len(set(seen)), 5)
        self.assertNotIn('inserted', seen)

    def test_metadata_rename_preserves_provider_and_filters(self):
        file = self.file('bytes-id', message_id=77)
        folder = Folder.objects.create(owner=self.user, name='Docs')
        response = self.mutate('/files/metadata/bytes-id/', {'display_name': 'Annual report.txt', 'folder_id': str(folder.pk), 'starred': True})
        self.assertEqual(response.status_code, 200)
        file.refresh_from_db()
        self.assertEqual((file.file_id, file.message_id, file.original_filename), ('bytes-id', 77, 'bytes-id.txt'))
        rows = self.client.get('/files/library/', {'q': 'Annual', 'view': 'starred', 'kind': 'document'}).json()['files']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['display_name'], 'Annual report.txt')
        self.assertEqual(self.mutate('/files/metadata/bytes-id/', {'display_name': '../no'}).status_code, 400)
        self.assertEqual(self.mutate('/files/metadata/bytes-id/', {'starred': 'false'}).status_code, 400)
        self.assertEqual(self.mutate('/files/metadata/bytes-id/', {'uploader': self.other.pk}).status_code, 400)
        foreign = Folder.objects.create(owner=self.other, name='Foreign')
        self.assertEqual(self.mutate('/files/metadata/bytes-id/', {'folder_id': str(foreign.pk)}).status_code, 404)

    def test_folders_duplicate_cycles_and_empty_delete(self):
        response = self.mutate('/files/folders/', {'name': 'Projects'}, 'post')
        self.assertEqual(response.status_code, 201)
        parent = response.json()['folder']['id']
        self.assertEqual(self.mutate('/files/folders/', {'name': 'Projects'}, 'post').status_code, 409)
        child = self.mutate('/files/folders/', {'name': 'Child', 'parent_id': parent}, 'post').json()['folder']['id']
        self.assertEqual(self.mutate(f'/files/folders/{parent}/', {'parent_id': child}).status_code, 409)
        self.assertEqual(self.mutate(f'/files/folders/{parent}/', {'parent_id': parent}).status_code, 409)
        self.assertEqual(self.client.delete(f'/files/folders/{parent}/').status_code, 409)
        self.assertEqual(self.client.delete(f'/files/folders/{child}/').status_code, 200)
        file = self.file('retained', folder_id=parent)
        StoredFile.all_objects.filter(pk=file.pk).update(deleted_at=timezone.now())
        self.assertEqual(self.client.delete(f'/files/folders/{parent}/').status_code, 409)
        StoredFile.all_objects.filter(pk=file.pk).update(folder=None)
        self.assertEqual(self.client.delete(f'/files/folders/{parent}/').status_code, 200)

    def test_shared_only_live_links_and_no_deleted_files(self):
        self.file('private')
        self.file('shared', is_public=True)
        self.file('expired', is_public=True, public_expires_at=timezone.now() - timedelta(seconds=1))
        trashed = self.file('trashed', is_public=True)
        StoredFile.all_objects.filter(pk=trashed.pk).update(deleted_at=timezone.now())
        self.assertEqual([f['file_id'] for f in self.client.get('/files/library/?view=shared').json()['files']], ['shared'])

    def test_bad_filters_and_json(self):
        for query in ['limit=0', 'limit=101', 'limit=abc', 'sort=sql', 'kind=unknown', 'view=admin', 'folder=bad', 'cursor=tampered']:
            self.assertEqual(self.client.get('/files/library/?' + query).status_code, 400, query)
        self.assertEqual(self.client.post('/files/folders/', '[]', content_type='application/json').status_code, 400)

    def test_large_library_keeps_response_bounded(self):
        StoredFile.objects.bulk_create([StoredFile(file_id=f'large-{n}', uploader=self.user,
            original_filename=f'{n:05}.txt', mime_type='text/plain', size_bytes=1,
            channel=self.channel) for n in range(10000)])
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get('/files/library/?folder=root&limit=50&sort=name')
        # Middleware may persist analytics; organisation must never query per file.
        file_reads = [q for q in queries if q['sql'].startswith('SELECT') and 'FROM "core_storedfile"' in q['sql']]
        self.assertEqual(len(file_reads), 2)
        payload = response.json()
        self.assertEqual(len(payload['files']), 50)
        self.assertTrue(payload['has_more'])
        self.assertEqual(payload['storage_summary']['file_count'], 10000)
