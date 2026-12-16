"""Run the built application against disposable local QA data, never the live DB.

From TeleStore/: ../.venv/Scripts/python.exe tools/run_build_preview.py
Uses localhost:8010, test-only credentials and a database under .build-preview/.
Provider network is blocked. No Celery worker/Beat is started by this helper.
"""
from pathlib import Path
import os
import socket
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['DJANGO_SETTINGS_MODULE'] = 'TeleStore.settings_test'
from django.conf import settings

runtime = ROOT / '.build-preview'
runtime.mkdir(exist_ok=True)
database = (runtime / 'preview.sqlite3').resolve()
assert database.parent == runtime.resolve()
settings.DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': str(database)}}
settings.CELERY_TASK_ALWAYS_EAGER = False
settings.PASSWORD_RESET_ORIGIN = 'http://127.0.0.1:8010'
settings.EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
settings.UPLOAD_STAGING_DIR = str(runtime / 'staging')
settings.UPLOAD_STAGING_BACKEND = 'filesystem'
settings.UPLOAD_RESUMABLE_DIR = str(runtime / 'resumable')
settings.MEDIA_ROOT = str(runtime / 'media')
settings.SESSION_COOKIE_SECURE = False
settings.CSRF_COOKIE_SECURE = False
settings.SECURE_SSL_REDIRECT = False

_connect = socket.socket.connect


def local_only(sock, address):
    if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
        return _connect(sock, address)
    raise RuntimeError('Provider network is disabled in the local build preview')


socket.socket.connect = local_only
import django
django.setup()
from django.core.management import call_command
from core.models import User, TelegramChannel, DiningRoom, DiningRoomMember, Folder, StoredFile

call_command('migrate', interactive=False, verbosity=0)
channel, _ = TelegramChannel.objects.get_or_create(chat_id='preview-not-a-provider', defaults={'name': 'Local QA storage'})
room, _ = DiningRoom.objects.get_or_create(name='Local QA', defaults={'current_channel': channel, 'backup_channel': channel})
for email, full_name, owner in [('owner@example.invalid', 'Project Owner', True), ('alex@example.invalid', 'Alex Morgan', False)]:
    user, created = User.objects.get_or_create(username=email, defaults={
        'email': email, 'full_name': full_name, 'is_staff': owner, 'is_superuser': owner})
    if created:
        user.set_password('LocalPreview!2026')
        user.save(update_fields=['password'])
    DiningRoomMember.objects.get_or_create(user=user, dining_room=room)
    for name in ('Work', 'Personal', 'Documents'):
        Folder.objects.get_or_create(owner=user, name=name)
    for index, (name, mime, size) in enumerate([
            ('Project brief.pdf', 'application/pdf', 2400000),
            ('Launch checklist.xlsx', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 128000),
            ('Readme.md', 'text/markdown', 4096),
            ('Website assets.zip', 'application/zip', 18500000)]):
        StoredFile.objects.get_or_create(file_id=f'qa-{user.pk}-{index}', defaults={
            'original_filename': name, 'mime_type': mime, 'size_bytes': size,
            'uploader': user, 'channel': channel, 'starred': index == 0,
            'folder': None, 'is_public': index == 2})

print('Built app: http://127.0.0.1:8010/landing/ (isolated QA database; providers blocked)', flush=True)
call_command('runserver', '127.0.0.1:8010', use_reloader=False, insecure_serving=True)
