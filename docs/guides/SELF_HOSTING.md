# Self-host TeleStore

Run the API, web app and metadata infrastructure yourself. File contents are stored in your configured Telegram channels; self-hosting TeleStore does not self-host Telegram.

The public developer hub is `/developers/`; this guide is also available at `/docs/?topic=self-host`. SDK integration remains at `/docs/client-library/`.

## Requirements and topology

The reference setup uses Linux, Python 3.11, Node.js 22.12 or later, PostgreSQL, Redis, private durable disk and an HTTPS reverse proxy. Windows works for development. The production Gunicorn and Celery instructions target Linux.

You need a Telegram application API ID/hash, a dedicated Telegram user account and one or more BotFather tokens. Keep the account available for initial code/2FA authorization. Your Telegram account and bots must be able to manage the configured channels.

| Process | Responsibility |
|---|---|
| Web/Gunicorn | Django auth/API and built React app |
| PostgreSQL | Accounts, ownership, file metadata, jobs, events and command audit |
| Redis | Celery broker/results |
| Default-queue worker | Bot/default background work and scheduled maintenance |
| Telegram-session worker | One process owning its Telethon session; threaded transfers |
| Beat | One scheduler for dispatch, reconciliation, heartbeats and maintenance |
| HTTPS proxy/static server | TLS, request forwarding and collected `/static/` assets |

Start on one host or use a shared private filesystem for staging. For hosts that cannot share staging paths, configure the existing S3-compatible staging mode; see [upload configuration](UPLOAD_CONFIGURATION_GUIDE.md). The optional Local Bot API gateway is separate software and deployment; hosted Bot API is the default.

For a platform that attaches its persistent volume to one application service, use the [single-host Railway deployment configuration](RAILWAY.md).

## Get a checkout

Clone [mxyptlik/telestore-server](https://github.com/mxyptlik/telestore-server), or your fork. Run the following commands from the new checkout:

```bash
git clone https://github.com/mxyptlik/telestore-server.git
cd telestore-server
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

On Windows create the environment with `py -3.11 -m venv .venv`, activate `.venv/Scripts/Activate.ps1`, and use `Copy-Item .env.example .env`. Do not copy local QA settings or credentials into a deployment.

## Configure the environment

Edit `.env` next to manage.py or supply process environment through your service manager. Set a unique SECRET_KEY and real Telegram credentials. `.env.example` is the source configuration reference.

Production example; replace every placeholder:

```env
DEBUG=False
ALLOWED_HOSTS=files.example.com
CSRF_TRUSTED_ORIGINS=https://files.example.com
SECURE_SSL_REDIRECT=True
DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/telestore
CELERY_BROKER_URL=redis://127.0.0.1:6379/0
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/1
CACHE_URL=redis://127.0.0.1:6379/2
FEATURE_SIGNUP=False
FEATURE_GOOGLE_LOGIN=False
TELEGRAM_SESSION_DIR=/srv/telestore/data/sessions
UPLOAD_DIRECT_ENABLED=False
UPLOAD_STAGING_BACKEND=filesystem
UPLOAD_STAGING_DIR=/srv/telestore/data/staging
UPLOAD_SCRATCH_DIR=/srv/telestore/data/scratch
UPLOAD_RESUMABLE_DIR=/srv/telestore/data/receipts
TELEGRAM_SESSION_QUEUE=telegram-session
TELEGRAM_SESSION_TRANSFER_CONCURRENCY=2
```

Create the private directories and give only the application/worker user read/write access. Web and workers must access the same configured authoritative staging files. Keep receipts, sessions, database and backup files outside public static roots. URL-encode database password characters. Use a protected Redis service and TLS for remote infrastructure as appropriate to the deployment.

For local HTTP development use DEBUG=True and local hosts/origins. Optional Google sign-in needs matching backend GOOGLE_CLIENT_ID(S) and public frontend VITE_GOOGLE_CLIENT_ID.

## Build and initialize

```bash
cd frontend
npm ci
npm run build
cd ..
python manage.py check_account_emails
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check --deploy --fail-level WARNING
python manage.py check_empty_launch
python manage.py sync_bot_from_env
```

The last command registers the configured bot(s), calling Telegram when needed. Run `check_empty_launch` before the first deployment while customer onboarding is paused. It verifies PostgreSQL, applied migrations, zero user accounts, closed password and Google registration, HTTPS settings, secure session and CSRF cookies, disabled direct uploads, and a shared Redis cache that supports atomic rate-limit counters. It also writes, verifies and removes a small synthetic object in the configured staging backend. Set `CACHE_URL` in production before running it. Use it before adding any operator accounts. Run `createsuperuser` when an operator needs access to `/owner/`. Normal storage accounts register through `/auth/signup/`, which assigns or provisions their room and channel. Provision Telegram access before testing signup.

For a fork/public site, copy frontend/.env.example to frontend/.env.local and set VITE_REPOSITORY_URL before building. VITE_ values are public build configuration; never put server credentials there.

## Authorize Telethon before workers

On the session host with the deployment environment, run `python manage.py shell` interactively:

```python
import asyncio
from core.telegram_utils import get_user_client, disconnect_client

async def authorize():
    client = await get_user_client(interactive=True)
    await disconnect_client(client)

asyncio.run(authorize())
```

Complete the phone/code and optional Telegram two-step verification in that terminal. This persists the deployment's Telegram session. Background imports, uploads and recovery use an existing authorized session and report when it needs reauthorization. Do not run two owner processes against that session directory or put session files in a Git repository/image.

### Optional: a second login for downloads

Files too large for a bot use the Telegram login above, which only one process can use at a time. A large download therefore makes large uploads and other large downloads wait. A second login to the **same account**, used only for downloads, removes that wait.

1. In an interactive terminal on the web server's host, run `python manage.py telegram_download_login`. Telegram sends a code; type it there. The login is saved as `telestore_download_session.session` in `TELEGRAM_SESSION_DIR`. Protect it like the first one.
2. Set `FEATURE_DOWNLOAD_LOGIN=True` and restart the web server.
3. To test it later, stop the web server and run `python manage.py telegram_download_login --check`.

Use one web process, the default in `deploy/gunicorn.conf.py`. If a second one starts, or the login stops working, downloads use the first login again and TeleStore records a `download_login.used_by_another_process` or `download_login.login_needed` alert. To undo, turn the feature off and restart. You can then sign the extra device out in Telegram under Settings > Devices.

## Start each process

Load the same deployment environment and virtualenv in each process. These commands assume default queues and run in the directory containing manage.py:

```bash
gunicorn TeleStore.wsgi:application --config deploy/gunicorn.conf.py --bind 127.0.0.1:8000 --workers 2
celery -A TeleStore worker -Q celery -l info -c 2
celery -A TeleStore worker -Q telegram-session -P threads -c 2 -l info
celery -A TeleStore beat -l info
```

Use a service manager to restart them and retain logs; each line is a separate service. Keep the session worker concurrency at or below TELEGRAM_SESSION_TRANSFER_CONCURRENCY. Change -Q if you configure queue names. Run only one Beat scheduler. More than one Telegram-session worker process requires distinct authorized sessions and staging/worker configuration, not a shared session file.

Scale both the worker and sessionworker Procfile process types, and run one Beat process.

## HTTPS and static assets

Terminate TLS at the trusted proxy. Forward application requests to127.0.0.1:8000, preserve Host and set X-Forwarded-Proto to the original scheme. Map `/static/` to the actual STATIC_ROOT populated by collectstatic (`staticfiles/` in this checkout). Configure the proxy request-body ceiling/timeouts for your chosen resumable chunk size. Do not serve private receipt/staging directories.

Django's production settings use secure cookies and HTTPS redirects. Only trust forwarded scheme headers from your proxy; do not expose the application upstream directly to untrusted clients. This project does not install a TLS certificate or a proxy configuration for your domain.

Upload completion copies and hashes the staged bytes before acknowledging the job. The Docker and Procfile commands give Gunicorn up to 600 seconds. Set `WEB_CONCURRENCY` in the service environment and measure simultaneous completions and downloads on the target host. Size the proxy's upstream timeout and the SDK's HTTP read timeout for the measured silence while uploads are staged at your chosen concurrency and limit. If the client times out after submitting an upload, look up its original idempotency key before replaying that same key and file.

Large multipart uploads use Django's temporary directory (typically `/tmp`) while TeleStore writes its staging copy. Budget space for one full copy per concurrent multipart request on the web temporary volume, plus the staging copies and existing retained files. If both directories share a filesystem, budget for both copies there. Two concurrent 2 GiB uploads used roughly 4 GiB in each location on the reference stack. Set `TMPDIR` in the web process environment to use another writable temporary volume. TeleStore checks `UPLOAD_DISK_MIN_FREE_BYTES` while growing the local copies, but simultaneous filesystem writers still require headroom. Size any proxy body spool separately if your proxy buffers uploads.

The [nginx example](../../deploy/nginx.conf.example) routes the built assets through WhiteNoise and sets separate body limits for multipart uploads and resumable chunks. Match the multipart limit to your deployment's file limit plus form overhead and the chunk limit to its resumable chunk size. Replace the hostname and certificate paths, and run `nginx -t` before reloading. The example assumes nginx is the public edge. Set `PASSWORD_RESET_TRUSTED_PROXIES` to the address Django sees for nginx, such as `127.0.0.1` for the loopback upstream in the example. If a load balancer sits in front of nginx, configure trusted client address attribution for that topology. [nginx proxy directives](https://nginx.org/en/docs/http/ngx_http_proxy_module.html)

## Container image

```bash
docker build -t telestore:local .
# For a fork:
docker build --build-arg VITE_REPOSITORY_URL=https://github.com/YOUR_ORG/TeleStore -t telestore:local .
```

Build from a clean checkout and supply private configuration and persistent data at runtime. The Docker build context excludes known credential and runtime files at every directory depth. CI checks those exclusions with synthetic files and verifies that public environment examples are retained.

The Dockerfile builds frontend and Python dependencies and starts Gunicorn on port 8000. Start PostgreSQL, Redis, the workers, Beat and any gateway separately. Run migrations and static collection as release tasks. Provide private persistent volumes and consistent environment settings. Serve the collected assets through WhiteNoise or your configured static service.

The Docker and Procfile commands use the same threaded Gunicorn configuration. Its worker heartbeat runs while a slow upload or download occupies a thread. Size the worker processes and threads for your expected concurrency and database connection budget. The proxy still controls request and response inactivity limits. [Gunicorn worker design](https://github.com/benoitc/gunicorn/blob/master/docs/content/design.md)

## Validate your deployment

Use `GET /healthz/` for process liveness and `GET /readyz/` to check whether the web process can read the application database. Readiness returns HTTP 503 if the account table is missing or unreadable. Configure the probe to require HTTP 200. These two paths also work over HTTP on the private Gunicorn upstream so a platform health check can read the response directly. Use HTTPS for checks through the public proxy. The probes make no Telegram or broker calls. Verify migrations with `check_empty_launch` for a first deployment and check both queue heartbeats separately before opening onboarding.

After the intended proxy, workers and Beat are running, use `python manage.py check_empty_launch --origin https://files.example.com --workers` from the deployment environment, substituting its real hostname. This repeats the database checks and verifies both public probes without credentials or redirects. Both must return HTTP 200 and `Cache-Control: no-store`. The command then waits up to 75 seconds for Beat heartbeats consumed after the check began on each configured queue. This verifies queue delivery. Test Telegram uploads separately.

An incomplete room provision can be resumed with `python manage.py resume_room_provision` using the authorized storage session.

The image defaults to PostgreSQL 16 client tools. If your server uses another major version, set `--build-arg POSTGRES_MAJOR=<server-major>` and exercise dump and restore against that version. The image obtains versioned client packages from the PostgreSQL project’s signed Debian repository.

1. Run `python manage.py check --deploy` and resolve findings for your environment.
2. In staging, sign up a synthetic account and confirm that its storage membership and channels are created. Use a fresh database with both registration paths disabled for a production deployment that must start with zero users.
3. Upload a small file and wait for authoritative success, then a representative larger file; verify both queues.
4. Download and compare bytes/hash; exercise HTTP ranges. Test signed sharing, expiry and revocation.
5. Test metadata search/move/rename/star, Trash and a provider-verified private restore.
6. Sign in as superuser at `/owner/`; verify queue heartbeats and real metrics. Missing probes remain uncollected.
7. Configure and rehearse backups/restoration using [backup recovery](BACKUP_RECOVERY.md), then enable any intended schedules/alert destinations.

The local preview fixture and unit tests do not prove provider delivery. See [operations](../../operations/README.md) for metric definitions, coverage, heartbeat scope and remaining collectors.

## Disclose hosted storage before onboarding

Account creation tells users that Telegram channels hold uploaded files. A hosted deployment also needs a published privacy policy and a contact for data requests. Document the operator, which data the deployment stores, why it stores that data, how it handles access and erasure requests, and the actual retention periods. Review the hosted use and disclosures against the [Telegram API terms](https://core.telegram.org/api/terms) and [Bot developer terms](https://telegram.org/tos/bot-developers).

- Identify the configured storage providers. PostgreSQL holds account and file metadata, Telegram holds primary file bytes and configured replicas, and the selected staging backend holds temporary upload bytes. Include database snapshots and any offsite storage in the retention inventory.
- Verify encryption at rest for the hosted database, snapshots, staging and scratch storage. Keep the storage encryption keys separate from the stored data. Confirm the disk or bucket configuration on the deployment and include Bot API data in the review. [Bot developer terms, section 4](https://telegram.org/tos/bot-developers)
- Distinguish Trash from permanent deletion. A trashed file is hidden and can remain recoverable for `BACKUP_RECOVERY_DAYS`. With `BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=True`, the service retains the final copy after that window. With the setting disabled, eligible files still require an explicit purge.
- Test the deletion procedure on synthetic data. Account for retained snapshots and uncertain provider outcomes before publishing an erasure commitment.
- Use the operator's own Telegram application credentials. Section 3.3 requires apps that provide access to Telegram channel content to support sponsored messages. Confirm how it applies when TeleStore serves only uploaded documents from private storage channels. Record the outcome before onboarding. [Telegram API terms, sections 2 and 3](https://core.telegram.org/api/terms)

## Update and roll back

Before applying migrations to an existing deployment, run `python manage.py check_account_emails` against the intended database. It exits with an error and prints the affected account IDs if normalized emails collide. Review ownership privately before correcting the accounts. The check only reads the database, and the migration also stops if collisions remain.

Back up the database/configuration and record the current release. Build assets, run migrations before new traffic, then restart web and both workers plus Beat together. Keep previous assets available during rollout for already-open browser sessions. Follow migration-specific rollback notes; do not unapply organization/telemetry migrations while new processes run. Additive tables can remain if the application release is rolled back.

## Troubleshooting

| Symptom | First check |
|---|---|
| Upload received but never stored | Both workers, Beat, queue names, dispatch/job state and shared staging access |
| HTTP 507 during upload | Free space on web temporary/staging volumes and `UPLOAD_DISK_MIN_FREE_BYTES`. Retry using the existing browser receipt or SDK request key. |
| Session busy / SQLite lock | Duplicate processes using one Telegram session directory |
| Signup cannot provision storage | Dedicated account authorization, channel permissions/capacity and bot registration |
| CSRF403 after changing host | Exact HTTPS CSRF_TRUSTED_ORIGINS, allowed host, cookies and proxy scheme |
| Missing JS/CSS | Fresh build, collectstatic and `/static/` mapping; retain old hashed assets during release |
| Restore blocked | Recovery window, retained verified copy and configured retention policy |

Repository contribution workflow: [CONTRIBUTING](../../CONTRIBUTING.md). Existing engineering runbooks remain authoritative for detailed storage and recovery behavior.

## Password recovery

Configure the trusted frontend origin and SMTP sender before enabling recovery. See [password recovery setup](PASSWORD_RECOVERY.md). The local preview uses an in-memory mail backend and sends no email.
