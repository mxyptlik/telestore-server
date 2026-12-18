import json
from contextlib import closing
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import DisallowedHost
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.http import HttpRequest
from django.utils import timezone

from core.features import enabled
from core.models import User
from core.staging import StagingNotFoundError, get_staging_backend
from operations.models import WorkerHeartbeat
from operations.tasks import heartbeat_queues


class Command(BaseCommand):
    help = 'Verify the initial hosted deployment has a migrated, empty PostgreSQL database and closed registration.'

    def add_arguments(self, parser):
        parser.add_argument('--origin', help='Also verify the public HTTPS liveness and database readiness endpoints.')
        parser.add_argument('--workers', action='store_true',
                            help='Wait up to 75 seconds for new Beat heartbeats from the configured worker queues.')

    def handle(self, *args, **options):
        problems = []
        if connection.vendor != 'postgresql':
            problems.append('Configure PostgreSQL as the default database.')
        if settings.DEBUG or not settings.SECURE_SSL_REDIRECT:
            problems.append('Set DEBUG=False and SECURE_SSL_REDIRECT=True.')
        if not settings.SESSION_COOKIE_SECURE or not settings.CSRF_COOKIE_SECURE:
            problems.append('Enable secure session and CSRF cookies.')
        if enabled('signup') or enabled('google_login'):
            problems.append('Set FEATURE_SIGNUP=False and FEATURE_GOOGLE_LOGIN=False.')
        if settings.UPLOAD_DIRECT_ENABLED:
            problems.append('Set UPLOAD_DIRECT_ENABLED=False.')
        if settings.CACHES['default']['BACKEND'] != 'django.core.cache.backends.redis.RedisCache':
            problems.append('Configure a shared Redis cache using CACHE_URL.')
        if problems:
            raise CommandError('\n'.join(problems))

        try:
            executor = MigrationExecutor(connection)
            if executor.migration_plan(executor.loader.graph.leaf_nodes()):
                raise CommandError('Apply the pending migrations before checking the empty launch.')
            if User.objects.exists():
                raise CommandError('The launch database already contains user accounts.')
        except DatabaseError:
            raise CommandError('Could not verify the launch database. Check its connection and migration status.') from None
        self.check_shared_cache()
        self.check_staging()
        if options['origin'] is not None:
            self.check_public_probes(options['origin'])
        if options['workers']:
            self.check_worker_queues()
        self.stdout.write(self.style.SUCCESS('Migrated PostgreSQL verified with zero user accounts and closed registration.'))

    def check_shared_cache(self):
        key = f'telestore:launch-cache:{uuid4().hex}'
        try:
            if not cache.add(key, 1, timeout=30) or cache.incr(key) != 2 or cache.get(key) != 2:
                raise CommandError('The shared Redis cache did not retain the expected counter.')
            cache.delete(key)
        except CommandError:
            raise
        except Exception:
            raise CommandError('Could not verify the shared Redis cache. Check CACHE_URL and service access.') from None
        self.stdout.write(self.style.SUCCESS('Shared Redis cache and atomic rate-limit counter verified.'))

    def check_staging(self):
        payload = b'TeleStore initial staging readiness probe.'
        try:
            backend = get_staging_backend()
            staged = backend.write([payload])
        except Exception:
            raise CommandError('Could not write the launch staging probe. Check staging configuration and capacity.') from None
        try:
            backend.verify(staged, expected_size=len(payload), expected_sha256=sha256(payload).hexdigest())
        except Exception:
            raise CommandError('Could not verify the launch staging probe.') from None
        finally:
            try:
                backend.delete(staged)
                backend.stat(staged)
            except StagingNotFoundError:
                pass
            except Exception:
                raise CommandError('Could not remove the launch staging probe. Check staging delete access.') from None
            else:
                raise CommandError('The launch staging probe remained readable after deletion.')
        self.stdout.write(self.style.SUCCESS('Upload staging write, integrity verification and cleanup verified.'))

    def check_worker_queues(self):
        queues = heartbeat_queues()
        started = timezone.now()
        deadline = monotonic() + 75
        while True:
            try:
                observed = set(WorkerHeartbeat.objects.filter(
                    queue__in=queues, observed_at__gt=started, observed_at__lte=timezone.now(),
                ).values_list('queue', flat=True))
            except DatabaseError:
                raise CommandError('Could not read the worker heartbeat records.') from None
            missing = queues - observed
            if not missing:
                self.stdout.write(self.style.SUCCESS('New Beat heartbeats received from all configured worker queues.'))
                return
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise CommandError(f'No new Beat heartbeats from: {", ".join(sorted(missing))}.')
            sleep(min(2, remaining))

    def check_public_probes(self, origin):
        try:
            parts = urlsplit(origin)
            if (
                parts.scheme != 'https' or not parts.hostname or parts.username is not None
                or parts.path not in ('', '/') or '?' in origin or '#' in origin
                or any(character.isspace() for character in origin) or parts.port == 0
            ):
                raise ValueError
        except ValueError:
            raise CommandError('Supply an HTTPS origin without credentials, a path, a query, or a fragment.') from None

        request = HttpRequest()
        request.META['HTTP_HOST'] = parts.netloc
        try:
            request.get_host()
        except DisallowedHost:
            raise CommandError('Include the public origin hostname in ALLOWED_HOSTS.') from None

        for path, status in (('/healthz/', 'alive'), ('/readyz/', 'ready')):
            try:
                with closing(HTTPSConnection(parts.hostname, parts.port or 443, timeout=10)) as https:
                    https.request('GET', path)
                    response = https.getresponse()
                    if response.status != 200:
                        raise CommandError(f'Public probe {path} returned HTTP {response.status}. Expected 200.')
                    directives = response.getheader('Cache-Control', '').lower().split(',')
                    if 'no-store' not in {directive.strip() for directive in directives}:
                        raise CommandError(f'Public probe {path} must return Cache-Control: no-store.')
                    body = response.read(513)
                if len(body) > 512 or json.loads(body) != {'status': status}:
                    raise ValueError
            except (HTTPException, OSError):
                raise CommandError(f'Could not reach public probe {path} over trusted HTTPS.') from None
            except ValueError:
                raise CommandError(f'Public probe {path} returned an unexpected response.') from None
        self.stdout.write(self.style.SUCCESS('Public HTTPS liveness and readiness verified.'))
