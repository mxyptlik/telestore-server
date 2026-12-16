# TeleStore Repair Results

> Historical checkpoint at `44c681b`. Later streaming, session-ownership, recovery,
> recycle-bin, purge, and environment work supersedes several open items.

Date: 2026-09-09

Baseline: `C:\Users\User\Desktop\telestore_library\TeleStore-review-2026-09-09.md`

Plan: `docs/archive/REPAIR_PLAN.md`

## Before And After

| Area | Before | After |
| --- | --- | --- |
| Python test discovery | Default: 85 passed, 2 failed; expanded: 109 passed, 14 failed | Full discovery is configured; 138 passed, no warnings |
| Frontend tests | Command passed with no tests | 2 behavior tests pass; no-test success removed |
| Frontend source reproducibility | Six required `frontend/src/lib` files ignored and absent from Git | Ignore corrected and all six files tracked |
| Runtime data in current Git index | SQLite DB, Celery schedule files, and bytecode tracked | Removed from current index; local files preserved and ignored |
| Test isolation | Inherited production database, broker, and credentials could win | Tests force in-memory SQLite, memory broker/results, temporary sessions/staging, fake credentials, and block external sockets |
| API key status | Hashed keys existed, but inactive owners authenticated and later raw assignment could persist | Inactive owners rejected; any raw value is converted to a hash on save |
| Google account linking | Verified Google email silently linked to an existing password account | Provider identity binds by Google subject; automatic email collision returns 409 |
| Session management | Settings JSON returned raw Django session bearer values | API returns stable HMAC identifiers; revocation resolves them server-side |
| Stored content response | HTML/SVG could render inline on the authenticated application origin | Dangerous types are forced to attachment; CSP sandbox, nosniff and no-store headers added |
| Error exposure | Provider exception strings could reach clients | storage file/view/delete responses use sanitized errors |
| Staff backup POST | CSRF-exempt for staff sessions | Browser staff path requires CSRF; internal-token path remains available |
| URL scheme | Model generated `http://` links | URLs use `request.build_absolute_uri()` and preserve HTTPS |
| Upload status | Polled Redis result backend; effective read timeout could be 120 seconds | Durable UploadJob state is authoritative and normal status polling does not access Redis |
| Redis timeout config | Intended values placed where installed result backend ignored them | Explicit Celery Redis connect/read timeout settings added |
| Retry | Pending/processing jobs could be redispatched; original age caused immediate stuck state | Only failed jobs can retry, transition is conditional, active jobs are rejected, timeout uses latest state time |
| Worker duplication | Multiple workers could process the same job | Worker atomically claims a matching pending job/task; stale/duplicate tasks return ignored |
| Failed staged bytes | Worker deleted staging on success and failure | Success cleans staging; failure retains bytes for controlled retry |
| Requeue command | Could redispatch pending/active work | Defaults to failed jobs and uses the same guarded retry helper |
| Provider ID collision | Existing global record could be rewritten across owner/channel/message | Collisions are rejected before mutating the existing record |
| Bot transfer boundary | Bot path accepted up to 50 MiB although hosted retrieval supports 20 MiB | Bot threshold reduced to 20 MiB; larger files route through the user client |
| Delete failure | Database row deleted even when storage deletion failed | Returns 502 and retains the record for later retry |
| API key name | UI/model limits disagreed | Frontend and server enforce the model's 100-character limit |
| Copy feedback | React event target became null after clipboard await | Button captured before await; copied feedback verified by component test |
| File-card visibility | Newly added cards remained at animation opacity zero | File cards render visibly without one-time DOM animation dependency |
| Sharing expiry | Applying unchanged timed share could make it permanent | Existing expiry is preserved unless the user intentionally changes it |
| Dashboard job retry | Retry always resent local bytes | Upload ID is retained; failed jobs call server retry, active jobs resume status polling |
| SDK recovery | Polling existed but errors lost recoverable identity; no retry/resume API | `retry_upload()`, `wait_for_upload()`, typed error IDs, close/context-manager support added |
| SDK upload memory | Upload sources normalized into complete byte buffers | Multipart encoder streams file/path/file-like sources and preserves position |
| SDK image validation | Invalid image was uploaded before validation error | MIME validation occurs before network side effects |
| SDK URL upload | Remote response fully buffered without incremental cap | Response streams to temporary storage with a 2 GiB running limit |
| SDK destination download | Destination overwritten before transfer completed | Temporary sibling file is atomically replaced only after success |
| SDK release metadata | Still versioned as initial 0.1.0 | Local package metadata advanced to 0.2.0 with streaming dependency |
| Analytics copy | File counts and stored size were labelled API calls/bandwidth | UI labels them completed uploads and stored bytes |
| Framework support | Django 5.1.7, unsupported | Django 5.2.17 LTS and compatible django-celery-beat installed/pinned |
| Container build/start | `npm install`, Node 18, no app command/build-time Google ID | Node 22, `npm ci`, build arg, explicit Gunicorn command |
| Automatic backup/failover | Beat named unsafe/unregistered recovery tasks | Schedule explicitly disabled until recovery is corrected and restore-tested |

## Commits Created

- `b608d56` `chore: isolate tests and remove runtime artifacts from tracking`
- `0817f62` `fix: secure file access and claim upload jobs atomically`
- `1fdd2a4` `fix: add recoverable SDK uploads and dashboard feedback tests`
- `c8fd165` `chore: harden recovery and deployment defaults`

The second and third commits include checkpointing of compatible source/test work that already existed in the dirty checkout. Commit messages state this where material. No commits were pushed and no history was rewritten.

## Verification

- `DJANGO_SETTINGS_MODULE=TeleStore.settings_test python manage.py check`: passed.
- `DJANGO_SETTINGS_MODULE=TeleStore.settings_test python manage.py makemigrations --check --dry-run`: no changes detected.
- Full `pytest`: 138 passed in 4.43 seconds, no warnings.
- SDK regression coverage includes retry without byte resend, timeout identity, preflight image validation, and atomic failed downloads.
- Frontend Vitest: 2 tests passed.
- Frontend TypeScript check: passed.
- Frontend ESLint: passed.
- Frontend production build: passed; 101 modules transformed.
- Python dependency check: no broken requirements.

These are local isolated results, not production performance, live Telegram round-trip, remote PostgreSQL, concurrency-load, or restore certification.

## Still Outstanding

### Owner/Operational Actions

1. Rotate historical bot tokens and API keys; revoke Telegram sessions present in Git history. Their current validity and misuse need confirmation.
2. Coordinate a Git history rewrite after rotation if repository policy requires removing old binary secrets. Current commits only remove them from the current index.
3. Apply migrations 0006 and 0007 to each intended environment after taking a database backup. Migration 0007 adds `User.google_subject`.
4. Configure a nonempty `INTERNAL_BACKUP_TOKEN` only when non-browser backup triggering is required. Staff browser triggers use normal session plus CSRF.
5. Confirm a shared `UPLOAD_STAGING_DIR` and session ownership model when web and Celery run in separate machines/containers.
6. Build production frontend with `VITE_GOOGLE_CLIENT_ID`; confirm trusted proxy/TLS and canonical public origin settings.

### Engineering Work Not Safely Completed In This Pass

1. Backup/RAIC consolidation and restore correctness. The unsafe automatic schedule is disabled. Tuple metadata bugs, health classification, reconciliation, integrity verification, and a real restore drill remain.
2. Signup Telegram provisioning still spans external operations and database state without a complete saga/compensation model; concurrent dining-room allocation needs locking and a one-room-per-user invariant decision.
3. User-client downloads still materialize full Telegram content in server memory because the Telethon adapter returns bytes. SDK transfer memory was fixed, but server-side user-client streaming needs a dedicated adapter change and load tests.
4. Bot cooldown/membership coordination still uses process-local cache unless production config replaces it. Atomic in-flight bot capacity/fairness and provider `retry_after` scheduling remain.
5. Telethon session ownership/concurrency still needs an explicit dedicated-worker design and a noninteractive authorization runbook.
6. File deletion now preserves records on primary deletion failure, but backup-copy deletion/reconciliation remains part of the deferred backup design.
7. Untrusted content is substantially mitigated with attachment/CSP headers, but the strongest isolation is a separate cookieless file-delivery origin. That requires deployment/DNS configuration.
8. Authentication throttling, verified profile-email changes, password reset/first-password flow, persisted preferences/login history, pagination, and real request/transfer telemetry remain product work.
9. Frontend test coverage is no longer zero, but two tests are a starting gate, not comprehensive accessibility/E2E coverage.
10. The synchronous API contract for files larger than 20 MiB still returns 202 because a final response would require holding a request through a user-client transfer. Changing this requires an explicit compatibility decision.
11. Empty/duplicate legacy modules and templates remain pending cleanup after backup and route ownership decisions.

## Environment Changes

No `.env` file was read, printed, modified, or committed. Supported/required values affected by this work:

- `TELEGRAM_BOT_TOKENS`: optional comma-separated bot pool; legacy `TELEGRAM_BOT_TOKEN` remains supported.
- `UPLOAD_STAGING_DIR`: required to be visible to both web and worker processes for asynchronous uploads.
- `CELERY_REDIS_SOCKET_CONNECT_TIMEOUT`: optional, default 5 seconds.
- `CELERY_REDIS_SOCKET_TIMEOUT`: optional, default 5 seconds.
- `INTERNAL_BACKUP_TOKEN`: required only for trusted non-browser backup triggers.
- `VITE_GOOGLE_CLIENT_ID`: required at frontend image build time when Google sign-in is enabled.
- `TELEGRAM_SESSION_DIR`: must point to deliberately managed persistent storage for the authorized user-client session; it must never be committed.

## Release Recommendation

Do not call the entire original audit resolved yet. The repaired branch is materially safer and its local gates are green, but credential rotation and migrations are mandatory before deployment. Keep automatic backup/failover disabled. Before production, run an opt-in integration suite against disposable Telegram channels, a staging PostgreSQL/Redis deployment, shared staging, and separate web/worker processes; test 2 MiB, 20 MiB, over-20-MiB, retry, worker death, download integrity, deletion failure, and signed-link expiry.
