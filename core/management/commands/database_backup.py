from pathlib import Path
import tempfile
import uuid
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from core.database_backup import native_snapshot, encrypt_snapshot, decrypt_snapshot, read_key


class Command(BaseCommand):
    help = 'Create an encrypted native database snapshot or decrypt into a NEW drill file. Never restores over live DB.'

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['create', 'decrypt'])
        parser.add_argument('--output', required=True)
        parser.add_argument('--input')
        parser.add_argument('--execute', action='store_true')
        parser.add_argument('--s3-bucket', help='Optional private independent destination for encrypted backups')
        parser.add_argument('--s3-prefix', default='telestore-database/')
        parser.add_argument('--s3-endpoint', help='Optional HTTPS S3-compatible endpoint')

    def handle(self, *args, **options):
        output = Path(options['output']).resolve()
        if output.exists():
            raise CommandError('Output exists; select a new filename.')
        if options['s3_bucket'] and options['action'] != 'create':
            raise CommandError('Only encrypted create output may be uploaded to S3.')
        if options['s3_endpoint'] and not options['s3_endpoint'].startswith('https://'):
            raise CommandError('S3 endpoint must use HTTPS.')
        if not options['execute']:
            self.stdout.write(f"Would {options['action']} database backup into {output}")
            return
        from core.features import enabled
        if options['action'] == 'create' and not enabled('database_backups'):
            raise CommandError('Database backup creation is disabled.')
        operation_id = str(uuid.uuid4())
        from core.recovery import event
        if options['action'] == 'create':
            event(None, 'database_backup_started', operation_id=operation_id, output=str(output))
        try:
            from decouple import config
            key = read_key(config('DATABASE_BACKUP_KEY', default=''))
            if options['action'] == 'decrypt':
                if not options['input']:
                    raise ValueError('--input required for decryption')
                metadata = decrypt_snapshot(options['input'], output, key)
            else:
                with tempfile.TemporaryDirectory(prefix='telestore-db-snapshot-') as temp:
                    path = Path(temp) / 'snapshot'
                    engine = native_snapshot(settings.DATABASES['default'], path)
                    metadata = encrypt_snapshot(path, output, key, engine)
            if options['s3_bucket']:
                import boto3
                from botocore.config import Config
                from core.database_backup import digest
                client = boto3.client('s3', endpoint_url=options['s3_endpoint'],
                                     config=Config(connect_timeout=10, read_timeout=60, retries={'max_attempts': 3}))
                object_key = options['s3_prefix'].rstrip('/') + '/' + output.name
                checksum = digest(output)
                client.upload_file(str(output), options['s3_bucket'], object_key,
                                   ExtraArgs={'Metadata': {'sha256': checksum}})
                head = client.head_object(Bucket=options['s3_bucket'], Key=object_key)
                if head['ContentLength'] != output.stat().st_size or head.get('Metadata', {}).get('sha256') != checksum:
                    raise ValueError('Remote backup confirmation failed; local encrypted archive retained.')
            if options['action'] == 'create':
                event(None, 'database_backup_completed', operation_id=operation_id,
                      output=str(output), sha256=metadata['sha256'], remote=bool(options['s3_bucket']))
            self.stdout.write(f"Verified {metadata['engine']} snapshot: {output}")
        except Exception as exc:
            if options['action'] == 'create':
                event(None, 'database_backup_failed', operation_id=operation_id,
                      error_type=type(exc).__name__, local_archive_exists=output.exists())
            raise CommandError(f'Database backup failed ({type(exc).__name__}); no live database was replaced.') from None
