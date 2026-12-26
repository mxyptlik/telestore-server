import os
import atexit
import tempfile

_runtime = tempfile.TemporaryDirectory(prefix='telestore-tests-')
atexit.register(_runtime.cleanup)
os.environ.update({
    'SECRET_KEY': 'test-secret-key', 'DEBUG': 'True',
    'DATABASE_URL': 'sqlite:///:memory:',
    'TELEGRAM_API_ID': '12345', 'TELEGRAM_API_HASH': 'test-api-hash',
    'TELEGRAM_USER_PHONE': '+10000000000',
    'TELEGRAM_BOT_TOKEN': '123456:test-token', 'TELEGRAM_BOT_TOKENS': '',
    'GOOGLE_CLIENT_ID': 'google-client-id', 'GOOGLE_CLIENT_IDS': 'google-client-id',
    'UPLOAD_STAGING_DIR': _runtime.name,
    'UPLOAD_MAX_FILE_BYTES': str(2000 * 1024 ** 2),
    'UPLOAD_RESUMABLE_DIR': os.path.join(_runtime.name, 'receipts'),
    'UPLOAD_SCRATCH_DIR': os.path.join(_runtime.name, 'scratch'),
    'DATABASE_BACKUP_DIR': os.path.join(_runtime.name, 'backups'),
    'TELEGRAM_SESSION_DIR': _runtime.name,
    'CELERY_BROKER_URL': 'memory://', 'CELERY_RESULT_BACKEND': 'cache+memory://',
    'CACHE_URL': '', 'PASSWORD_RESET_TRUSTED_PROXIES': '',
})

BASE_DIR_VALUE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

os.environ.setdefault('SECRET_KEY', 'test-secret-key')
os.environ.setdefault('DEBUG', 'True')
os.environ.setdefault('DATABASE_URL', f"sqlite:///{os.path.join(BASE_DIR_VALUE, 'test.sqlite3')}")
os.environ.setdefault('TELEGRAM_API_ID', '12345')
os.environ.setdefault('TELEGRAM_API_HASH', 'test-api-hash')
os.environ.setdefault('TELEGRAM_USER_PHONE', '+10000000000')
os.environ.setdefault('TELEGRAM_BOT_TOKEN', '123456:test-token')
os.environ.setdefault('GOOGLE_CLIENT_ID', 'google-client-id')
os.environ.setdefault('GOOGLE_CLIENT_IDS', 'google-client-id')
os.environ.setdefault('UPLOAD_STAGING_DIR', os.path.join(BASE_DIR_VALUE, 'test_upload_staging'))

from .settings import *  # noqa: F401,F403,E402

# Feature tests override this explicitly; deployment environment must not affect tests.
FEATURE_FLAGS = {name: feature.default for name, feature in FEATURES.items()}

ALLOWED_HOSTS = ['testserver', 'localhost', '127.0.0.1']
DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
_postgres_test_url = os.environ.get('TELESTORE_TEST_POSTGRES_URL')
if _postgres_test_url:
    from uuid import uuid4
    import dj_database_url

    _database = dj_database_url.parse(_postgres_test_url)
    if (_database['ENGINE'] != 'django.db.backends.postgresql'
            or _database['HOST'] not in ('127.0.0.1', '::1', 'localhost')):
        raise ValueError('Use a disposable PostgreSQL server on loopback for tests.')
    _database['TEST'] = {'NAME': f'telestore_test_{uuid4().hex}'}
    DATABASES = {'default': _database}
CELERY_BROKER_URL = 'memory://'
CELERY_RESULT_BACKEND = 'cache+memory://'
TELEGRAM_SESSION_DIR = _runtime.name
TELEGRAM_SESSION_NAME = os.path.join(_runtime.name, 'test-session')
TELEGRAM_DOWNLOAD_SESSION_NAME = os.path.join(_runtime.name, 'test-download-session')
PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
INTERNAL_BACKUP_TOKEN = 'test-internal-token'
