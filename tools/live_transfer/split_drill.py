"""Live drill for big files (Stage 2, split uploads). No Docker needed.

The real SDK, views, part pipeline and Telegram transport run in this process
against a new SQLite database in a temporary folder. The Celery workers are the
only stand-in: their task bodies are called directly. Files are generated, and
everything is stored in a new private channel that is deleted at the end.

    python tools/live_transfer/split_drill.py --rehearse          # fake Telegram, no network
    python tools/live_transfer/split_drill.py --env PATH/.env --session PATH/telestore_session.session
    python tools/live_transfer/split_drill.py --env ... --cleanup RUN_FOLDER

Stop every other process that uses the Telegram session first. The session is
copied; the original is only read.
"""
import argparse
import asyncio
import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import traceback
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'sdk' / 'python'), str(Path(__file__).resolve().parent)]
PREFIX = 'telestore-split-qa-'
TITLE = 'TeleStore QA '
MIB = 1024 ** 2
SMALL_PART = 64 * 1024


def say(message):
    print(message, flush=True)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def configure(run_dir, credentials):
    for name in ('session', 'staging', 'receipts', 'scratch', 'backups'):
        (run_dir / name).mkdir(exist_ok=True)
    os.environ.update({
        'DJANGO_SETTINGS_MODULE': 'TeleStore.settings', 'SECRET_KEY': uuid4().hex * 2, 'DEBUG': 'True',
        'ALLOWED_HOSTS': 'testserver,example.test', 'SECURE_SSL_REDIRECT': 'False',
        'DATABASE_URL': 'sqlite:///' + (run_dir / 'drill.sqlite3').as_posix(), 'CACHE_URL': '',
        'CELERY_BROKER_URL': 'memory://', 'CELERY_RESULT_BACKEND': 'cache+memory://',
        'TELEGRAM_SESSION_DIR': str(run_dir / 'session'), 'TELEGRAM_BOT_TOKENS': '',
        'UPLOAD_STAGING_BACKEND': 'filesystem', 'UPLOAD_STAGING_DIR': str(run_dir / 'staging'),
        'UPLOAD_RESUMABLE_DIR': str(run_dir / 'receipts'), 'UPLOAD_SCRATCH_DIR': str(run_dir / 'scratch'),
        'DATABASE_BACKUP_DIR': str(run_dir / 'backups'), 'UPLOAD_DISK_MIN_FREE_BYTES': str(1024 ** 3),
        'FEATURE_SPLIT_UPLOADS': 'True', 'FEATURE_OPERATIONAL_ALERTS': 'False', 'UPLOAD_SPLIT_USERS': '',
        'UPLOAD_SPLIT_ALLOW_SLOW_HASH': 'True', 'UPLOAD_MAX_FILE_BYTES': str(50 * 1024 ** 3),
        'BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY': 'False', **credentials,
    })
    import django
    django.setup()
    logging.disable(logging.CRITICAL)
    from django.conf import settings
    # Never run against anything but this run's own files.
    require(Path(str(settings.DATABASES['default']['NAME'])).resolve().parent == run_dir, 'Database is not the disposable one')
    require(Path(settings.TELEGRAM_SESSION_NAME).resolve().parent == run_dir / 'session', 'Session is not the copy')


class LiveTelegram:
    """The channel, seen independently of the code under test."""

    def __init__(self, run_dir):
        self.marker = run_dir / 'channel.json'

    @staticmethod
    async def _with_client(work):
        from core.telegram_utils import disconnect_client, get_user_client
        client = await get_user_client()
        try:
            return await work(client)
        finally:
            await disconnect_client(client)

    def create(self):
        from telethon import functions
        title = TITLE + uuid4().hex[:12]

        async def work(client):
            result = await client(functions.channels.CreateChannelRequest(
                title=title, about='Disposable generated-file test', megagroup=False))
            chat = '-100' + str(result.chats[0].id)
            self.marker.write_text(json.dumps({'id': chat, 'title': title}), encoding='utf-8')
            return chat
        return asyncio.run(self._with_client(work))

    def documents(self, chat):
        """{message id: (size, caption)} of every document in the channel."""
        async def work(client):
            channel = await client.get_entity(int(chat))
            return {m.id: (m.document.size, m.message or '') async for m in client.iter_messages(channel) if m.document}
        return asyncio.run(self._with_client(work))

    def remove(self):
        if not self.marker.exists():
            return
        from telethon import functions
        marker = json.loads(self.marker.read_text(encoding='utf-8'))

        async def work(client):
            channel = await client.get_entity(int(marker['id']))
            require(channel.title == marker['title'] and channel.title.startswith(TITLE) and not channel.username,
                    'Channel identity changed; refusing deletion')
            await client(functions.channels.DeleteChannelRequest(channel))
        asyncio.run(self._with_client(work))
        self.marker.unlink()


class RehearsalTelegram:
    def __init__(self, fake):
        self.fake = fake

    def create(self):
        return '-100555'

    def documents(self, chat):
        return {mid: (len(m['data']), m['caption']) for (c, mid), m in self.fake.messages.items() if c == str(chat)}

    def remove(self):
        pass


class Faults:
    """Wraps the transport: loses the reply of chosen sends, as a killed worker would."""

    def __init__(self, inner):
        self.inner, self.script = inner, []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def upload(self, *args, **kwargs):
        from files.parts.transport import PartOutcomeUnknown
        fault = self.script.pop(0) if self.script else None
        if fault == 'killed before publishing':
            raise PartOutcomeUnknown(fault)
        started, size = time.monotonic(), os.path.getsize(args[0])
        sent = self.inner.upload(*args, **kwargs)
        seconds = time.monotonic() - started
        say(f'      sent a {size:,} byte part in {seconds:.1f} s ({size / 1000 / max(seconds, 0.001):,.0f} KB/s)')
        if fault == 'sent twice, reply lost':
            self.inner.upload(*args, **kwargs)
        if fault:
            raise PartOutcomeUnknown(fault)
        return sent


class Drill:
    def __init__(self, telegram, transport, part_mib):
        self.telegram, self.transport, self.part = telegram, transport, part_mib * MIB
        self.checks, self.cpu = [], 0.0

    def passed(self, name, started):
        cpu = time.process_time()
        seconds, used, self.cpu = time.monotonic() - started, cpu - self.cpu, cpu
        self.checks.append({'check': name, 'seconds': round(seconds, 1), 'cpu_seconds': round(used, 1)})
        say(f'PASS  {name} ({seconds:.1f} s, of which {used:.1f} s of processor time)')

    def prepare(self):
        from django.core.management import call_command
        from core.models import APIKey, DiningRoom, DiningRoomMember, TelegramChannel, User
        from telethon.crypto import aes, libssl
        say('Telegram encryption: ' + ('cryptg (fast)' if aes.cryptg else 'OpenSSL (fast)' if libssl.decrypt_ige
                                       else 'pure Python (SLOW: install cryptg)'))
        call_command('migrate', verbosity=0)
        require(User.objects.count() == 0, 'Expected an empty database')
        self.chat = self.telegram.create()
        self.cpu = time.process_time()
        self.channel = TelegramChannel.objects.create(name='split drill', chat_id=self.chat)
        room = DiningRoom.objects.create(name='split drill', current_channel=self.channel)
        self.user = User.objects.create_user(username='split-drill', email='qa@example.invalid', password=uuid4().hex)
        DiningRoomMember.objects.create(user=self.user, dining_room=room)
        self.key = APIKey.generate_key()
        APIKey.objects.create(user=self.user, key=self.key)

    def workers(self, upload_id):
        """What the Celery workers do, plus time passing for a transfer whose outcome was lost."""
        from core.models import StoredFilePart
        from django.utils import timezone
        from files.parts import pipeline
        for _ in range(4):
            pipeline.pump(upload_id, dispatch=False)
            for part_id in StoredFilePart.objects.filter(upload_id=upload_id, state='staged').values_list('pk', flat=True):
                outcome = pipeline.transfer_part(part_id)
                self.outcomes.append(outcome)
                if outcome == 'unknown':
                    StoredFilePart.objects.filter(pk=part_id).update(
                        lease_expires_at=timezone.now() - timedelta(seconds=1))

    def upload(self, data, name):
        from telestore import TeleStoreClient
        from tests.files.test_sdk_parallel_integration import DjangoAdapter
        from core.models import StoredFile
        self.outcomes = []
        with TeleStoreClient(api_key=self.key, base_url='https://example.test') as sdk:
            sdk._session.mount('https://', DjangoAdapter())
            sdk.poll_interval = 1
            result = sdk.upload_resumable(data, filename=name, idempotency_key=str(uuid4()), split=True)
        return StoredFile.objects.get(file_id=result.file_id)

    def check_messages(self, *files):
        """Telegram holds exactly one message per part of these files, with the right sizes."""
        from core.models import StoredFilePart
        from files.parts.transport import operation_marker
        actual = self.telegram.documents(self.chat)
        parts = list(StoredFilePart.objects.filter(file__in=files))
        require(sorted(actual) == sorted(p.message_id for p in parts),
                f'Telegram holds {len(actual)} documents; the database lists {len(parts)} parts')
        for part in parts:
            size, caption = actual[part.message_id]
            require(size == part.size and caption.endswith(operation_marker(part.operation_token)), 'A part message is wrong')

    def download(self, stored, start=None, end=None):
        from django.test import Client
        client = Client()
        client.force_login(self.user)
        headers = {} if start is None else {'HTTP_RANGE': f'bytes={start}-{end}'}
        response = client.get(f'/files/download/{stored.file_id}/', **headers)
        require(response.status_code == (200 if start is None else 206), f'Download HTTP {response.status_code}')
        return response.getvalue()

    def run(self):
        from django.test import override_settings
        from django.utils import timezone
        from core import recovery
        from core.models import PartOrphan, StoredFile
        with override_settings(UPLOAD_PART_SIZE_BYTES=self.part, UPLOAD_RESUMABLE_CHUNK_MAX_BYTES=4 * MIB):
            data = os.urandom(2 * self.part + MIB + 7)
            started = time.monotonic()
            big = self.upload(data, 'big.bin')
            require(big.part_count == 3 and big.content_sha256 == hashlib.sha256(data).hexdigest(), 'Stored record is wrong')
            self.check_messages(big)
            self.passed(f'SDK upload of {len(data):,} bytes as 3 messages', started)
            started = time.monotonic()
            require(self.download(big) == data, 'Downloaded bytes differ')
            self.passed('full download is byte-identical', started)
            started = time.monotonic()
            for edge in (self.part, 2 * self.part):
                require(self.download(big, edge - 1000, edge + 999) == data[edge - 1000:edge + 1000], 'Range bytes differ')
            self.passed('ranges across both part boundaries', started)
        with override_settings(UPLOAD_PART_SIZE_BYTES=SMALL_PART, UPLOAD_RESUMABLE_CHUNK_MAX_BYTES=SMALL_PART):
            kept, small = [big], os.urandom(2 * SMALL_PART + 9)
            for fault in ('reply lost after publishing', 'killed before publishing', 'sent twice, reply lost'):
                started = time.monotonic()
                self.transport.script = [fault]
                stored = self.upload(small, 'fault.bin')
                require('unknown' in self.outcomes, 'The fault was not exercised')
                from files.parts import pipeline
                pipeline.delete_orphans()
                kept.append(stored)
                self.check_messages(*kept)
                require(self.download(stored) == small, 'Recovered file differs')
                self.passed(f'{fault}: recovered with no duplicate or missing message', started)
        started = time.monotonic()
        victim = kept.pop()
        recovery.soft_delete(victim.pk, self.user.pk)
        recovery.restore(victim.pk, self.user)
        victim.refresh_from_db()
        require(victim.deleted_at is None and self.download(victim) == small, 'Restore failed')
        self.passed('trash and restore', started)
        started = time.monotonic()
        recovery.soft_delete(victim.pk, self.user.pk)
        StoredFile._base_manager.filter(pk=victim.pk).update(recoverable_until=timezone.now() - timedelta(seconds=1))
        recovery.purge(victim.pk, self.user.pk)
        require(not PartOrphan.objects.filter(resolved_at__isnull=True).exists(), 'Some deletions are still queued')
        self.check_messages(*kept)
        require(self.download(kept[-1]) == small, 'Another file was damaged by the purge')
        self.passed('permanent delete removed only its own messages', started)
        started = time.monotonic()
        from core.invariant_monitors import run_monitors
        bad = [r.name for r in run_monitors(record_alerts=False) if r.violations or r.error]
        require(not bad, f'Monitors report: {bad}')
        self.passed('every production monitor is clean', started)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--rehearse', action='store_true')
    parser.add_argument('--env', type=Path)
    parser.add_argument('--session', type=Path)
    parser.add_argument('--part-mib', type=int, default=11, help='above 10 to use the parallel sender (default 11)')
    parser.add_argument('--cleanup', type=Path)
    args = parser.parse_args()
    if not args.rehearse and not args.env:
        parser.error('Give --env, or --rehearse for a run without Telegram.')
    if not args.rehearse and not args.cleanup and not args.session:
        parser.error('Give --session.')
    names = ('TELEGRAM_API_ID', 'TELEGRAM_API_HASH', 'TELEGRAM_USER_PHONE', 'TELEGRAM_BOT_TOKEN')
    if args.rehearse:
        secrets = dict(zip(names, ('12345', 'fake', '+10000000000', '123456:fake')))
    else:
        from run import credentials
        secrets = {k.removeprefix('LIVE_QA_'): v for k, v in credentials(args.env).items() if k.removeprefix('LIVE_QA_') in names}
    run_dir = args.cleanup.resolve() if args.cleanup else Path(tempfile.mkdtemp(prefix=PREFIX)).resolve()
    require(run_dir.name.startswith(PREFIX), 'Not a folder created by this script')
    say(f'Run folder: {run_dir}')
    if not args.rehearse and not args.cleanup:
        from run import copy_session
        (run_dir / 'session').mkdir()
        copy_session(args.session.resolve(), run_dir / 'session' / 'telestore_session.session')
    configure(run_dir, secrets)
    from files.parts import transport as transports
    if args.rehearse:
        from tests.files.parts_support import FakeTelegram
        fake = FakeTelegram()
        telegram, faults = RehearsalTelegram(fake), Faults(fake)
    else:
        telegram, faults = LiveTelegram(run_dir), Faults(transports.TelegramPartTransport())
    drill, status = Drill(telegram, faults, args.part_mib), 'passed'
    if not args.cleanup:
        transports.set_transport(faults)
        try:
            with patch('files.parts.pipeline.schedule_pump', drill.workers), \
                    patch('files.parts.pipeline.schedule_transfer', lambda part_id: None):
                drill.prepare()
                drill.run()
        except (Exception, KeyboardInterrupt) as error:  # always reach the cleanup below
            # Provider errors can carry private details: print only local assertions and code locations.
            status = 'failed'
            say(f'FAIL  {type(error).__name__}: {error if isinstance(error, AssertionError) else "(message hidden)"}')
            for frame in traceback.extract_tb(error.__traceback__)[-6:]:
                say(f'      {Path(frame.filename).name}:{frame.lineno} {frame.name}')
    cleaned = False
    try:
        telegram.remove()
        cleaned = True
    except Exception as error:
        say(f'Channel cleanup failed ({type(error).__name__}). Retry with --cleanup "{run_dir}"')
    if not args.cleanup:
        say(json.dumps({'status': status, 'channel_deleted': cleaned, 'checks': drill.checks}))
    if cleaned:
        from django.db import connections
        connections.close_all()
        shutil.rmtree(run_dir, ignore_errors=True)
        if run_dir.exists():
            say(f'Some temporary files are still locked; delete this folder: {run_dir}')
    return 0 if status == 'passed' and cleaned else 1


if __name__ == '__main__':
    raise SystemExit(main())
