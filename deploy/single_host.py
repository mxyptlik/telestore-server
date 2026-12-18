"""Run the web service, both Celery queues and Beat on one Linux host."""

import os
import signal
import subprocess
import sys
from pathlib import Path
from threading import Event
from time import monotonic


ROOT = Path(__file__).resolve().parents[1]


def service_commands(environment):
    if environment.get('UPLOAD_WORKER_ID'):
        raise ValueError('Leave UPLOAD_WORKER_ID empty when running both worker processes on one host.')
    port = environment.get('PORT', '8000')
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError('PORT must be a valid TCP port.')
    queue = environment.get('TELEGRAM_SESSION_QUEUE', 'telegram-session')
    concurrency = environment.get('TELEGRAM_SESSION_TRANSFER_CONCURRENCY', '2')
    if (not queue or queue == 'celery' or ',' in queue or any(character.isspace() for character in queue)
            or not concurrency.isdecimal() or int(concurrency) < 1):
        raise ValueError('Configure a separate Telegram session queue and positive concurrency.')
    celery = [sys.executable, '-m', 'celery', '-A', 'TeleStore']
    return {
        'web': [sys.executable, '-m', 'gunicorn', 'TeleStore.wsgi:application',
                '--config', 'deploy/gunicorn.conf.py', '--bind', f'0.0.0.0:{port}'],
        'worker': [*celery, 'worker', '--hostname=worker@%h', '-Q', 'celery', '-l', 'info', '--concurrency=2'],
        'sessionworker': [*celery, 'worker', '--hostname=sessionworker@%h', '-Q', queue,
                          '-P', 'threads', '-c', concurrency, '-l', 'info'],
        'beat': [*celery, 'beat', '-l', 'info'],
    }


def stop_processes(processes, grace_seconds):
    for process in processes:
        if process.poll() is None:
            process.terminate()

    deadline = monotonic() + grace_seconds
    for process in processes:
        try:
            process.wait(timeout=max(0, deadline - monotonic()))
        except subprocess.TimeoutExpired:
            pass

    # Each child is a process group leader. Clean up any surviving descendants,
    # even if their supervisor exited first. Normal shutdown signals the leader
    # alone so Gunicorn and Celery can drain their own work.
    for process in processes:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def run_processes(commands, stopping, grace_seconds, *, one_shot=False):
    children = {}
    try:
        for name, command in commands.items():
            if stopping.is_set():
                return 0
            print(f'Starting {name}', flush=True)
            children[name] = subprocess.Popen(command, cwd=ROOT, start_new_session=True)

        while not stopping.is_set():
            for name, process in children.items():
                code = process.poll()
                if code is None:
                    continue
                if one_shot:
                    return code if code >= 0 else 1
                print(f'{name} exited unexpectedly with status {code}.', file=sys.stderr, flush=True)
                return code if code > 0 else 1
            stopping.wait(0.2)
        return 0
    finally:
        stop_processes(list(children.values()), grace_seconds)


def main():
    if os.name != 'posix':
        raise SystemExit('The single-host deployment entrypoint requires Linux.')
    commands = service_commands(os.environ)
    grace_seconds = int(os.environ.get('TELESTORE_SHUTDOWN_GRACE_SECONDS', '55'))
    if grace_seconds < 0:
        raise ValueError('TELESTORE_SHUTDOWN_GRACE_SECONDS must be nonnegative.')

    stopping = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda _signal, _frame: stopping.set())

    preparation = (
        ('migrate', [sys.executable, 'manage.py', 'migrate', '--noinput']),
        ('collectstatic', [sys.executable, 'manage.py', 'collectstatic', '--noinput']),
    )
    for name, command in preparation:
        result = run_processes({name: command}, stopping, grace_seconds, one_shot=True)
        if result or stopping.is_set():
            return result
    return run_processes(commands, stopping, grace_seconds)


if __name__ == '__main__':
    raise SystemExit(main())
