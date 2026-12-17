import os
import socket
import subprocess
import sys
import time
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest import skipIf


ROOT = Path(__file__).resolve().parents[2]
CONFIG = 'deploy/gunicorn.conf.py'


@skipIf(os.name == 'nt', 'Gunicorn requires a POSIX server')
def test_slow_upload_and_download_outlive_the_worker_heartbeat_timeout(tmp_path):
    (tmp_path / 'transfer_fixture.py').write_text(
        '''import time

def app(environ, start_response):
    path = environ['PATH_INFO']
    if path == '/download':
        start_response('200 OK', [('Content-Length', '8')])
        yield b'head'
        time.sleep(4.5)
        yield b'tail'
        return
    output = environ['wsgi.input'].read(8) if path == '/upload' else b'alive'
    start_response('200 OK', [('Content-Length', str(len(output)))])
    yield output
''',
        encoding='utf-8',
    )
    env = os.environ.copy()
    env.pop('GUNICORN_CMD_ARGS', None)
    with socket.socket() as listener, (tmp_path / 'gunicorn.log').open('w+') as log:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        host, port = listener.getsockname()
        fd = listener.fileno()
        server = subprocess.Popen(
            [sys.executable, '-m', 'gunicorn', 'transfer_fixture:app', '--config', str(ROOT / CONFIG),
             '--bind', f'fd://{fd}', '--workers', '1', '--timeout', '2'],
            cwd=tmp_path, env=env, pass_fds=(fd,), stdout=log, stderr=log,
        )
        listener.close()

        def assert_live(timeout):
            with closing(HTTPConnection(host, port, timeout=timeout)) as connection:
                connection.request('GET', '/healthz/')
                response = connection.getresponse()
                assert response.status == 200 and response.read() == b'alive'

        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    assert_live(1)
                    break
                except OSError:
                    if server.poll() is not None or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)

            with closing(HTTPConnection(host, port, timeout=8)) as download:
                download.request('GET', '/download')
                response = download.getresponse()
                assert response.status == 200 and response.read(4) == b'head'
                assert_live(4)
                assert response.read() == b'tail'

            with closing(HTTPConnection(host, port, timeout=8)) as upload:
                upload.putrequest('POST', '/upload')
                upload.putheader('Content-Length', '8')
                upload.endheaders(b'head')
                time.sleep(4.5)
                assert_live(2)
                upload.send(b'tail')
                response = upload.getresponse()
                assert response.status == 200 and response.read() == b'headtail'
        except Exception as error:
            log.seek(0)
            raise AssertionError(f'Gunicorn transfer check failed:\n{log.read()}') from error
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
