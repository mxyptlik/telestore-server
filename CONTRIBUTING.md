# Contributing to TeleStore

TeleStore is file storage with a web app, Django backend and Python SDK. Open `/developers/` when running the site, or use the repository guides below.

## Choose a change

Report a reproducible bug, improve documentation, add regression coverage, or propose a feature. For a change that affects architecture, API contracts or storage semantics, describe the problem and approach in an issue before implementation. Use the Issues and Pull requests tabs of the repository you are contributing to; forks may have a different upstream.

## Set up

Fork and clone the repository, create a branch, and use Python 3.11 and Node.js 22.12 or later.

```bash
git switch -c describe-your-change
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip install -e "./sdk/python[dev]"
cd frontend
npm ci
npm run build
cd ..
```

On Windows use `py -3.11 -m venv .venv` and `.venv/Scripts/Activate.ps1` in PowerShell. Linux is the reference production host because the application uses Gunicorn and Celery workers.

## Work without Telegram

```bash
python tools/run_build_preview.py
```

Open http://127.0.0.1:8010/landing/. The launcher creates disposable metadata and accounts in `.build-preview/preview.sqlite3`, isolates receipt/staging paths, blocks external provider connections and does not run Celery workers. Local credentials are documented in [build status](docs/planning/revamp/BUILD-STATUS.md). This is a UI development fixture, not a real storage deployment. Provider completion, live downloads and provider-verified restore require your own integration environment.

For hot reloading, run Django on port 8000 with your configured development environment and `npm run dev` from frontend/; Vite proxies API traffic to port 8000. Do not point development work at a production database.

## Test your change

The Python suite uses SQLite unless `TELESTORE_TEST_POSTGRES_URL` points to a disposable PostgreSQL instance on loopback. With that setting, it creates and removes a uniquely named database. GitHub Actions runs both database variants and verifies the frontend build and SDK packaging.

```bash
python -m pytest -q
cd frontend
npm test
npm run type-check
npm run lint
npm run build
```

The backend suite selects isolated Django test settings and blocks external network connections. A test using provider doubles does not prove live Telegram behavior. For backend changes, also run:

```bash
python manage.py check --settings=TeleStore.settings_test
python manage.py makemigrations --check --dry-run --settings=TeleStore.settings_test
```

If models change, include the migration. Add focused regression coverage for changed behavior rather than tests that only repeat implementation details.

## Keep contracts intact

- Preserve account ownership checks, session/CSRF protection and private-by-default files.
- Rename/move are metadata operations; do not resend provider bytes.
- A received upload is not a successful stored file. Preserve durable finalization, idempotency and unknown-outcome reconciliation.
- Preserve existing SDK routes and response compatibility; document deliberate contract changes.
- Owner platform data and controls require active superuser access. Missing telemetry is not an observed zero or a healthy service.
- Never commit `.env`, keys, Telegram sessions, database files, staged bytes, backup archives or customer content. Use generated fixtures; redact issue reports.

Read [system design](docs/architecture/SYSTEM_DESIGN.md), [upload configuration](docs/guides/UPLOAD_CONFIGURATION_GUIDE.md) and [backup/recovery](docs/guides/BACKUP_RECOVERY.md) before changing their domains.

## Submit a pull request

Explain the concrete problem and resulting behavior. Link the relevant issue and include checks run. Add UI screenshots where useful and migration, rollout and rollback notes for backend/schema changes. Keep the change focused and update affected docs with the code. A maintainer reviews passing checks before merging. Use the PR checklist to document regression coverage and operational impact.

## Licence and attribution

TeleStore is [MIT licensed](LICENSE). Keep existing copyright and licence notices when redistributing the project. Third-party dependencies and bundled fonts retain their own licences. Submit only changes you have the right to contribute; this repository does not require a separate contributor agreement.

## Public repository

The maintainer-designated project repository is https://github.com/mxyptlik/telestore-server. Use its Issues and Pull requests tabs for contributions. Forks can set VITE_REPOSITORY_URL to their own source location before building the website. A repository link is not a claim that a hosted service or matching package release is available.
