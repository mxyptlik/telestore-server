"""Verify Docker's real build context with generated fixtures."""

import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


PRIVATE_PATHS = (
    '.env',
    '.pypirc',
    'frontend/.env.local',
    'frontend/.npmrc',
    'sdk/python/.env',
    'deploy/local/.envrc',
    'deploy/local/production.env',
    'deploy/local/.netrc',
    'deploy/local/local_settings.py',
    'deploy/local/credentials.json',
    'deploy/local/credentials/.env.example',
    'deploy/local/service-account-prod.json',
    'deploy/local/certificate.key',
    'deploy/local/.ssh/deploy-key',
    'frontend/test-results/trace.zip',
    'var/runtime/sessions/telestore.session',
    'var/runtime/db.sqlite3-wal',
    'var/runtime/upload_staging/file.bin',
    'var/runtime/database_backups/metadata.pgdump',
)
PUBLIC_PATHS = (
    '.env.example',
    'frontend/.env.example',
    'deploy/local/.env.staging.example',
    'deploy/local/.envrc.example',
    'frontend/src/main.tsx',
    'requirements.txt',
)


def main():
    with TemporaryDirectory(prefix='telestore-build-context-') as directory:
        context = Path(directory, 'context')
        output = Path(directory, 'export')
        context.mkdir()
        shutil.copyfile(Path(__file__).resolve().parents[1] / '.dockerignore', context / '.dockerignore')
        (context / 'Dockerfile').write_text('FROM scratch\nCOPY . /context/\n', encoding='utf-8')
        for name in (*PRIVATE_PATHS, *PUBLIC_PATHS):
            fixture = context / name
            fixture.parent.mkdir(parents=True, exist_ok=True)
            fixture.write_text('Synthetic test fixture\n', encoding='ascii')

        subprocess.run(
            ['docker', 'build', '--quiet', '--output', f'type=local,dest={output}', str(context)],
            check=True,
        )

        copied = output / 'context'
        included_private = [name for name in PRIVATE_PATHS if (copied / name).exists()]
        missing_public = [name for name in PUBLIC_PATHS if not (copied / name).is_file()]
        if included_private or missing_public:
            raise SystemExit(f'Private fixtures included: {included_private}. Public fixtures missing: {missing_public}.')

    print('Docker excluded private fixtures and kept public examples and sources.')


if __name__ == '__main__':
    main()
