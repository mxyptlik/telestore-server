# Deploy TeleStore on Railway

This is the single-host launch configuration for a Railway project. The web server, both worker queues and Beat run as four separate processes inside one Docker service. They share a single persistent volume for authoritative upload staging, browser receipts and the authorized Telegram session. PostgreSQL and Redis run as private services in the same environment.

## Project layout

| Resource | Configuration |
|---|---|
| `telestore` | Public application service from `mxyptlik/telestore-server`, using the repository Dockerfile |
| `Postgres` | Private PostgreSQL 16 service with persistent storage and backups |
| `Redis` | Private Redis service with authentication and durable persistence |
| Application volume | Attach to `telestore` at `/data`; start with 40 GB for the default 20 GiB staged-data budget, concurrent transfers and reserve |

Use a single application replica. A Railway volume cannot be shared between services or replicas, and volume-backed redeploys may briefly interrupt traffic. A paid plan is needed for this topology and its storage requirements. Actual charges depend on compute, storage and network usage. [Railway volumes](https://docs.railway.com/volumes/reference) · [Pricing](https://docs.railway.com/pricing)

## Service settings

Connect the public server repository to the app service. Use the Dockerfile builder and set these deployment settings in the dashboard:

| Setting | Value |
|---|---|
| Start command | `python deploy/single_host.py` |
| Healthcheck path | `/readyz/` |
| Healthcheck timeout | 300 seconds or a measured longer startup budget |
| Restart policy | On Failure or Always |
| Deployment overlap | 0 seconds |
| Deployment draining | 60 seconds; at least the supervisor's configured shutdown grace plus margin |
| Replicas | 1 |

Generate the public domain. Railway injects `PORT`; the startup command uses it. The healthcheck uses `healthcheck.railway.app`, so include that hostname in `ALLOWED_HOSTS`. See [Railway deployment healthchecks](https://docs.railway.com/deployments/healthchecks) and [deployment teardown](https://docs.railway.com/deployments/deployment-teardown).

## Application service variables

Use the names below for the initial launch. Keep credentials in the service's private variables. Generate a fresh `SECRET_KEY`, and configure the existing Telegram application and dedicated account credentials from `.env.example`. Do not upload the local development `.env` or any session file to the public repository.

```env
DEBUG=False
SECURE_SSL_REDIRECT=True
ALLOWED_HOSTS=${{RAILWAY_PUBLIC_DOMAIN}},healthcheck.railway.app
CSRF_TRUSTED_ORIGINS=https://${{RAILWAY_PUBLIC_DOMAIN}}
PASSWORD_RESET_ORIGIN=https://${{RAILWAY_PUBLIC_DOMAIN}}
DATABASE_URL=${{Postgres.DATABASE_URL}}
CELERY_BROKER_URL=${{Redis.REDIS_URL}}
CELERY_RESULT_BACKEND=redis://USER:PASSWORD@PRIVATE_REDIS_HOST:PORT/1
CACHE_URL=redis://USER:PASSWORD@PRIVATE_REDIS_HOST:PORT/2
FEATURE_SIGNUP=False
FEATURE_GOOGLE_LOGIN=False
UPLOAD_DIRECT_ENABLED=False
UPLOAD_STAGING_BACKEND=filesystem
UPLOAD_STAGING_DIR=/data/staging
UPLOAD_RESUMABLE_DIR=/data/receipts
UPLOAD_SCRATCH_DIR=/data/scratch
TELEGRAM_SESSION_DIR=/data/sessions
TELEGRAM_SESSION_QUEUE=telegram-session
TELEGRAM_SESSION_TRANSFER_CONCURRENCY=2
UPLOAD_WORKER_ID=
TELESTORE_SHUTDOWN_GRACE_SECONDS=55
RAILWAY_DEPLOYMENT_DRAINING_SECONDS=60
RAILWAY_DEPLOYMENT_OVERLAP_SECONDS=0
```

Replace the two Redis URL placeholders using the credentials and private hostname from the generated `Redis.REDIS_URL`, selecting logical databases 1 and 2. Use URL-encoded credentials. Keep PostgreSQL and Redis private; do not create public TCP proxies for them. Configure `PASSWORD_RESET_TRUSTED_PROXIES` with the actual trusted ingress peer address after verifying which peer presents Railway's `X-Real-IP` header. Do not trust addresses chosen by clients. See [Railway service variables](https://docs.railway.com/variables) and [private networking](https://docs.railway.com/networking/private-networking).

Set `VITE_REPOSITORY_URL=https://github.com/mxyptlik/telestore-server` if needed at build time. Keep the Google login feature disabled until its OAuth configuration and domain are verified. Configure SMTP and backup storage separately from the corresponding [password recovery](PASSWORD_RECOVERY.md) and [backup and recovery](BACKUP_RECOVERY.md) guides.

## First deployment and session authorization

The startup command runs Django migrations and collects static files before starting the four processes. On the running app service, use Railway's SSH/terminal access to register the configured bot and authorize the Telegram user session. Follow [Telethon authorization in the self-hosting guide](SELF_HOSTING.md#authorize-telethon-before-workers); `/data/sessions` holds the session across redeploys.

Execute on the app service, using its runtime environment and replacing the origin with the actual public hostname:

```bash
python manage.py sync_bot_from_env
python manage.py check_empty_launch --origin https://files.example.com --workers
```

The check must pass while PostgreSQL has zero user accounts and both signup features are disabled. Then rehearse with disposable accounts and channels in a separate staging environment before opening production registration.

## File-size and interruption checks

Railway's public edge requires an incoming request body to complete within five minutes. Its overall HTTP request and inactivity limits also apply. TeleStore's browser upload path and the SDK's `upload_resumable()` and `upload_resumable_async()` (0.2.2 and later) send bounded chunks. Use a smaller SDK `chunk_size` when connections are slow, and persist the request UUID to resume an interrupted source. Legacy `upload()` and `upload_async()` still send one multipart request. Test the effective limits and live Telegram throughput at the selected deployment before advertising full-size transfers. [Railway HTTP limits](https://docs.railway.com/networking/public-networking/specs-and-limits)

Keep one copy of the staged data budget and enough ephemeral web temporary space for concurrent multipart requests. Verify `/data` is mounted, the disk reserve is sufficient, both worker queues receive fresh heartbeats, and an interrupted transfer preserves its authoritative job or receipt. Compare uploaded and downloaded SHA-256 hashes for both browser and SDK. These are hosted release gates, even after the isolated packaged rehearsal passes.

The local single-host rehearsal verified worker-exit recovery and two simultaneous 2 GiB resumable SDK uploads, including lost chunk and completion responses. Both transfers took longer than five minutes overall, while each observed chunk request took less than 18 seconds. [Durability results](../planning/revamp/DURABILITY-CASES.md#packaged-stress-drill)
