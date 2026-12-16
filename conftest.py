"""
Pytest configuration for TeleStore Django project
"""
import os
import django
import socket
from unittest.mock import patch
from django.test.utils import setup_databases, teardown_databases

_old_config = None
_network_guard = None
_connect = socket.socket.connect


def _offline_connect(sock, address):
    # Windows asyncio uses loopback sockets internally.
    if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
        return _connect(sock, address)
    raise RuntimeError('External network access is disabled in unit tests')

def pytest_configure():
    """Configure Django settings for pytest"""
    global _network_guard
    os.environ['DJANGO_SETTINGS_MODULE'] = 'TeleStore.settings_test'
    _network_guard = patch.object(socket.socket, 'connect', _offline_connect)
    _network_guard.start()
    django.setup()


def pytest_sessionstart(session):
    global _old_config
    _old_config = setup_databases(verbosity=0, interactive=False)


def pytest_sessionfinish(session, exitstatus):
    if _old_config is not None:
        teardown_databases(_old_config, verbosity=0)
    if _network_guard is not None:
        _network_guard.stop()
