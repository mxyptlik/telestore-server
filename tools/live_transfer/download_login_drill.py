"""Live comparison of downloads with the download login off and on. No Docker needed.

Run it yourself in a terminal. If the folder holding --session has no download
login yet, Telegram sends you a code first; type it here and nowhere else. The
new login is saved next to --session and reused by later runs.

    python tools/live_transfer/download_login_drill.py --rehearse      # fake Telegram, no network
    python tools/live_transfer/download_login_drill.py --env PATH/.env --session PATH/telestore_session.session

One generated 12 MiB file and one small file go to a new private channel, which
is deleted at the end. Stop anything else that uses these logins first. If the
channel could not be deleted, split_drill.py --cleanup RUN_FOLDER --env ... does it.
"""
import argparse
import asyncio
import json
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from unittest.mock import patch

from split_drill import (
    MIB, PREFIX, Drill, Faults, LiveTelegram, RehearsalTelegram, configure, require, say,
)

TRANSFER, DOWNLOAD = 'telestore_session.session', 'telestore_download_session.session'


class LoginDrill(Drill):
    def __init__(self, *args):
        super().__init__(*args)
        self.times = {'off': {}, 'on': {}}

    def open(self, stored, start=None, end=None):
        """(response iterator, seconds until its first bytes, those bytes)"""
        from django.test import Client
        client = Client()
        client.cookies.load(self.cookies)
        headers = {} if start is None else {'HTTP_RANGE': f'bytes={start}-{end}'}
        started = time.monotonic()
        response = client.get(f'/files/download/{stored.file_id}/', **headers)
        require(response.status_code == (200 if start is None else 206), f'Download HTTP {response.status_code}')
        chunks = iter(response.streaming_content)
        first = next(chunks)
        return response, chunks, time.monotonic() - started, first

    def fetch(self, stored, expected, start=None, end=None):
        started = time.monotonic()
        response, chunks, first_seconds, first = self.open(stored, start, end)
        try:
            require(first + b''.join(chunks) == expected, 'Downloaded bytes differ')
        finally:
            response.close()
        return first_seconds, time.monotonic() - started

    def compare(self, mode, stored, data):
        times = self.times[mode]
        middle = len(data) // 3
        times['open a file (s)'] = round(statistics.median(
            self.fetch(stored, data[:1000], 0, 999)[0] for _ in range(3)), 2)
        times['skip ahead (s)'] = round(statistics.median(
            self.fetch(stored, data[at:at + 1000], at, at + 999)[0]
            for at in (middle, 2 * middle, middle + MIB)), 2)
        times['whole file (s)'] = round(self.fetch(stored, data)[1], 1)
        results, errors = [], []

        def worker():
            from django.db import connections
            try:
                results.append(self.fetch(stored, data))
            except Exception as error:
                cause = error.__cause__ or error.__context__
                last = traceback.extract_tb(error.__traceback__)[-1]
                errors.append(f'{type(error).__name__} < {type(cause).__name__} at {Path(last.filename).name}:{last.lineno}')
            finally:
                connections.close_all()

        started = time.monotonic()
        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        times['two people at once, both done (s)'] = round(time.monotonic() - started, 1)
        times['slower person waits for first bytes (s)'] = round(max((r[0] for r in results), default=0), 1)
        times['downloads that failed'] = len(errors)
        for error in errors:
            say(f'      failed download ({mode}): {error}')
        require(mode == 'off' or not errors, 'A download failed with the download login on')

    def transfer_login_is_free(self):
        from core.telegram_utils import SESSION_NAME, SessionFileLock, TelegramSessionBusyError
        try:
            SessionFileLock(f'{SESSION_NAME}.owner.lock', 0.5).acquire().release()
            return True
        except TelegramSessionBusyError:
            return False

    def prepare(self):
        super().prepare()
        from django.test import Client
        client = Client()
        # Sign in once: simultaneous sign-ins would collide in this run's SQLite database.
        client.force_login(self.user)
        self.cookies = {name: cookie.value for name, cookie in client.cookies.items()}

    def run(self):
        from django.conf import settings
        from django.test import override_settings
        from core import download_login
        flags = {**settings.FEATURE_FLAGS}
        with override_settings(UPLOAD_PART_SIZE_BYTES=self.part, UPLOAD_RESUMABLE_CHUNK_MAX_BYTES=4 * MIB):
            data = os.urandom(self.part + MIB)
            started = time.monotonic()
            big = self.upload(data, 'big.bin')
            self.passed(f'test file stored ({len(data):,} bytes, {big.part_count} messages)', started)
            for mode in ('off', 'on'):
                with override_settings(FEATURE_FLAGS={**flags, 'download_login': mode == 'on'}):
                    started = time.monotonic()
                    self.compare(mode, big, data)
                    self.passed(f'downloads with the download login {mode}: every byte correct', started)
                    started = time.monotonic()
                    response, chunks, _, first = self.open(big)
                    try:
                        free = self.transfer_login_is_free()
                        require(free == (mode == 'on'), f'Upload login free during a download: {free}')
                        if mode == 'on':
                            small = os.urandom(200_000)
                            other = self.upload(small, 'small.bin')
                            self.passed('an upload finished while a download was running', started)
                            started = time.monotonic()
                        require(first + b''.join(chunks) == data, 'The held download was damaged')
                    finally:
                        response.close()
                    self.passed('uploads would have to wait (the old problem)' if mode == 'off'
                                else 'the held download then finished correctly', started)
                    if mode == 'on':
                        require(not download_login._last_report, 'The download login fell back to the transfer login')
            require(self.download(other) == small, 'The file uploaded during a download differs')
            self.check_messages(big, other)
        say('')
        say(f'{"":42}{"off":>8}{"on":>8}')
        for name in self.times['off']:
            say(f'{name:42}{self.times["off"][name]:>8}{self.times["on"][name]:>8}')


def rehearsal(fake):
    """Uploads use the fake transport; downloads run the real login code on a fake client."""
    from tests.core.test_download_login import FakeAccount
    from core.telegram_utils import stream_file_via_user_client

    class Account(FakeAccount):
        @staticmethod
        def content(message_id, size):
            return next(m['data'] for (_, mid), m in fake.messages.items() if mid == message_id)

    class Transport(Faults):
        def stream(self, chat_id, message_id, part_size, offset, length):
            return stream_file_via_user_client(message_id, chat_id, part_size, offset=offset, length=length)

    return Transport(fake), patch('core.telegram_utils.TelegramClient', Account())


def sign_in(folder):
    """Create the download login in this run's folder, then keep it next to the transfer login."""
    from django.conf import settings
    from core.telegram_utils import disconnect_client, get_user_client

    async def start():
        client = await get_user_client(interactive=True, lock_timeout=1,
                                       session_name=settings.TELEGRAM_DOWNLOAD_SESSION_NAME)
        await disconnect_client(client)

    say('Telegram will send a code to your Telegram app. Type it below (nobody else needs it).')
    asyncio.run(start())
    shutil.copyfile(f'{settings.TELEGRAM_DOWNLOAD_SESSION_NAME}.session', folder / DOWNLOAD)
    say(f'Signed in. Saved as {folder / DOWNLOAD}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--rehearse', action='store_true')
    parser.add_argument('--env', type=Path)
    parser.add_argument('--session', type=Path)
    args = parser.parse_args()
    if not args.rehearse and not (args.env and args.session):
        parser.error('Give --env and --session, or --rehearse for a run without Telegram.')
    names = ('TELEGRAM_API_ID', 'TELEGRAM_API_HASH', 'TELEGRAM_USER_PHONE', 'TELEGRAM_BOT_TOKEN')
    saved = None if args.rehearse else args.session.resolve().parent
    if saved and not (saved / DOWNLOAD).exists():
        require(sys.stdin.isatty(), 'The first run needs an interactive terminal for the Telegram code')
    if args.rehearse:
        secrets = dict(zip(names, ('12345', 'fake', '+10000000000', '123456:fake')))
    else:
        from run import credentials
        secrets = {k.removeprefix('LIVE_QA_'): v for k, v in credentials(args.env).items()
                   if k.removeprefix('LIVE_QA_') in names}
    run_dir = Path(tempfile.mkdtemp(prefix=PREFIX)).resolve()
    say(f'Run folder: {run_dir}')
    (run_dir / 'session').mkdir()
    if args.rehearse:
        (run_dir / 'session' / DOWNLOAD).write_bytes(b'placeholder')
    else:
        from run import copy_session
        copy_session(args.session.resolve(), run_dir / 'session' / TRANSFER)
        if (saved / DOWNLOAD).exists():
            copy_session(saved / DOWNLOAD, run_dir / 'session' / DOWNLOAD)
    configure(run_dir, secrets)
    from django.conf import settings
    from core import download_login
    from files.parts import transport as transports
    require(Path(settings.TELEGRAM_DOWNLOAD_SESSION_NAME).resolve().parent == run_dir / 'session',
            'Download login is not the copy')
    status, cleaned, drill, fake_client = 'passed', False, None, None
    if args.rehearse:
        from tests.files.parts_support import FakeTelegram
        fake = FakeTelegram()
        telegram, (faults, fake_client) = RehearsalTelegram(fake), rehearsal(fake)
        fake_client.start()
    else:
        telegram, faults = LiveTelegram(run_dir), Faults(transports.TelegramPartTransport())
    transports.set_transport(faults)
    try:
        if saved and not (saved / DOWNLOAD).exists():
            sign_in(saved)
        drill = LoginDrill(telegram, faults, 11)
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
    download_login._owner.shutdown()
    try:
        telegram.remove()
        cleaned = True
    except Exception as error:
        say(f'Channel cleanup failed ({type(error).__name__}). Run folder kept: {run_dir}')
    if fake_client:
        fake_client.stop()
    say(json.dumps({'status': status, 'channel_deleted': cleaned, 'times': drill.times if drill else {}}))
    if cleaned:
        from django.db import connections
        connections.close_all()
        shutil.rmtree(run_dir, ignore_errors=True)
        if run_dir.exists():
            say(f'Some temporary files are still locked; delete this folder: {run_dir}')
    return 0 if status == 'passed' and cleaned else 1


if __name__ == '__main__':
    raise SystemExit(main())
