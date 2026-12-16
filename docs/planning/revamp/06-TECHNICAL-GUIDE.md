# TeleStore technical guide and documentation plan

This is a source-grounded maintenance/integration guide plus the proposed documentation structure for the revamp. Current commands below are existing interfaces; links to proposed APIs explicitly identify future implementation. Documentation organization follows the task-first progression of the [Strands Python quickstart](https://strandsagents.com/docs/user-guide/sdk/quickstart/python/): prerequisites, first result, concepts, focused guides, reference and operations. TeleStore does not require Strands or an AI agent runtime.

## Start with a private file

Prerequisites: a configured TeleStore deployment; provisioned owner account; a key created by that account; Python version supported by the local SDK (package metadata says ≥3.9). Server requirements differ (documented Python ≥3.10; container uses 3.11). Check the released package version independently; this repository's SDK version is 0.2.0, not proof that PyPI publishes the same code.

For this checkout, install the local package from `TeleStore/`:

```powershell
python -m pip install ./sdk/python
$env:TELESTORE_BASE_URL = 'http://127.0.0.1:8000'
# Set TELESTORE_API_KEY locally using your secret manager or shell session.
# Never paste a real key into documentation, screenshots or client bundles.
```

Example source: [private lifecycle](examples/private_lifecycle.py). It uploads generated JSON, downloads through authenticated SDK access, then deliberately creates and revokes an expiring public share. Run only against an intended non-production deployment because it creates a file and briefly enables a share.

```python
import os
from telestore import TeleStoreClient

with TeleStoreClient(
    api_key=os.environ['TELESTORE_API_KEY'],
    base_url=os.environ['TELESTORE_BASE_URL'],
) as client:
    stored = client.upload_json({'example': True}, filename='example.json')
    assert client.download_json(stored.file_id) == {'example': True}
    # stored.view_url still requires owner authentication while private.
    try:
        share = client.share(stored.file_id, expires_in_seconds=3600)
        assert share['share_download_url']  # Handle privately; never log the link.
    finally:
        client.make_private(stored.file_id)
```

Expected result: an owner file exists; authenticated retrieval returns the submitted data; the explicit public share is revoked afterward. This is not a file-integrity guarantee across every provider failure mode or a claim of end-to-end encryption. Do not publish generated share links in test logs. The supplied example file redacts the link output.

## Upload, wait and recover from interruption

`client.upload(path)` may wait for a server job and returns UploadedFile. `upload_async(path)` completes its HTTP upload then returns job information; it is synchronous Python, not an async coroutine. Preserve task/job IDs. Use `get_upload_status(task_id)` and `wait_for_upload(task_id)` to check an existing operation after your waiting window ends. Poll advice comes from server.

Do not automatically re-upload after a timeout. Inspect phase/allowed retry first. `retry_upload(upload_id)` requests server-side retry of an eligible failed operation and does not resubmit the local bytes. Current S3-aware retry availability needs the fixes documented in the gap register; do not assume all retained remote sources pass the existing local-path check.

For HTTP integrations, POST multipart `file` to `/files/upload/` with `x-api-key`. Expect HTTP 200 final or 202 pending; explicitly request background mode with `?async=true` or `Prefer: respond-async`. Default small synchronous work and explicit direct mode differ from durable accepted jobs. Never treat 202 as proof of Telegram persistence.

Browser receipt protocol uses session+CSRF: POST metadata, PATCH chunks with Upload-Offset, HEAD confirmed offset after interruption, POST complete. An expired receipt cannot resume; a File object is not preserved by storing receipt ID. Browser shutdown can require reselection. Display received bytes separately from provider confirmation.

## Download and share correctly

Use `client.download(file_id, destination='artifact.bin', resume=True)` for large/resumable disk downloads. Partial bytes live at `artifact.bin.part`; completion replaces the destination. Without destination the SDK returns bytes in memory. `get_url()` constructs an application endpoint without network lookup or sharing permission.

One HTTP byte range is supported. A 206 response must contain matching Content-Range; 416 can mean the requested offset is past the end. The SDK handles compatible restart/finalization behavior. Preserve content isolation headers; view route may force attachment for unsafe MIME types. Signed share links bind the allowed mode/expiry/version; private owner URLs and public signed URLs have different access semantics.

`delete()` moves to bin. `list_trash()`, `restore()` and `list_replicas()` inspect/recover under owner policy. `permanently_delete()` is eligible only after expiry with retention permitting purge. `delete_replica()` removes/suppresses an extra copy only if a verified survivor remains. Keep minimal audit records. Database archives may contain historical metadata and are not erased by per-file purge.

## SDK reference map

| Task | Existing method | Result/important behavior |
|---|---|---|
| Upload | upload, upload_image, upload_text, upload_json | UploadedFile after final result; size/MIME helpers |
| Job handling | upload_async, get_upload_status, wait_for_upload, retry_upload | Job dictionaries/status or UploadedFile; preserve IDs on errors |
| Download | download, download_text, download_json | bytes/Path, string, decoded JSON respectively |
| Lists/URLs | list_files, list_file_ids, get_url | Owner metadata/IDs; URL construction is not access grant |
| Share | share, make_private | Sharing metadata; explicit public opt-in |
| Recovery | list_trash, restore, list_replicas, delete_replica, permanently_delete | Guarded owner operations; conflict/expiry policies |
| Remote ingestion | url_upload | SDK fetches source then uploads; not a general server-side URL proxy |
| Lifetime/errors | context manager/close, TeleStoreError subclasses | FeatureDisabledError separate from authentication; UploadError can preserve job identifiers |

Publish exact signatures from source and test docs fixtures per release. Never show a raw owner API key in runnable frontend JS. Keep API-host config explicit and use HTTPS in deployment.

## Local application setup

From `TeleStore/`, use a Python virtual environment, install `requirements.txt`, configure secrets locally, migrate and create an operator account. The existing README describes `python manage.py runserver 127.0.0.1:8000`; frontend uses `npm ci` and `npm run dev` in `frontend/` (Vite 5173 proxy). Do not publish .env/session/staged bytes.

Required processes: web, general Celery worker, dedicated session queue worker, Beat, Redis and database. The one session-owning worker for a session can use:

```powershell
celery -A TeleStore worker -Q telegram-session -P threads -c 2
```

Match `-c` to measured capacity and keep it ≤TELEGRAM_SESSION_TRANSFER_CONCURRENCY (default 2); no second process may use the same session file. Keep the general worker on appropriate separate queues so default queue configuration cannot accidentally create another session owner. The README's simple `-P solo` command is a development starting point, not the final concurrent topology.

Do not start live workers as a documentation validation step. Test commands use explicit isolated settings; no production configuration is needed for source checks.

## Deployment architecture and requirements

| Profile | Topology | Preconditions and limits |
|---|---|---|
| Single host baseline | Same-origin web/static, PostgreSQL, Redis, workers/Beat, durable private receipt/staging/session mounts | Process isolation, one Beat/one session owner, capacity/backups/probes configured |
| Split hosts (proposed rollout) | Web replicas, shared database/broker, S3 staging, workers and session owner service | Receipt partial storage/affinity solved; backend-aware retry, eligible-worker routing, source/scratch access and live drills pass |
| Local Bot API | Additional private gateway service with durable cache/storage as needed | Upload+download tested together; worker path mapping for file URI, no public token-bearing endpoint |
| Optional AWS deployment | Containers/VMs with private database/broker/storage and ADOT/CloudWatch mapping | Separate hosting/IAM/cost/region decision; this packet creates no infrastructure |

Docker builds frontend with Node 22 and backend with Python 3.11. Vite production base `/static/`; Django reads frontend/dist/index.html and WhiteNoise serves configured assets. Docker CMD does not run release migrations/collectstatic or workers/Beat; Procfile web command does. Choose one documented release procedure, not a mixture of implicit startup behavior.

Recommended release sequence: build immutable image and record release SHA; run tests/schema compatibility; take verified independent metadata backup; apply backward-compatible migrations as a single release job; collect/build static assets and check deep links; deploy compatible workers and web; validate readiness and same-origin session/CSRF; canary file lifecycle; then expand rollout. When schema/execution ownership changes, pause admission, drain/classify active attempts, migrate, deploy compatible process generation and reopen. Never delete retained staging as rollout cleanup.

Serve app/API on same origin initially. Existing CORS setting names do not install middleware. A split-origin deployment requires explicit middleware, credentialed CORS allowlist, SameSite/secure cookie decisions, CSRF trusted origins and preflight tests. Do not solve this by disabling CSRF or broad wildcard credentialed origins.

Gateway mode: current adapter constructs hosted/local method/file URLs. The [official Local Bot API documentation](https://core.telegram.org/bots/api#using-a-local-bot-api-server) distinguishes local upload/download capabilities. Do not equate 2 GiB application limit with provider decimal 2,000 MB limits. Compute the minimum effective per-route byte limit from validated gateway/provider capabilities; file URI only with identical private mount path. Session-account transfers remain governed by authorization, locks and account limits.

## Operate and observe

Install telemetry in stages: request/stream outcomes and structured logging; outbox/attempt/worker correlation; resource/dependency sensors and independent synthetics; scoped read console; audited controls. [Operations specification](04-OBSERVABILITY-CONTROL.md) defines signals, freshness, access, SLO proposals and runbooks. A new console panel is not complete until data provenance and missing-data behavior are known.

Backups: configure destinations, verify copies and perform a recovery drill before enabling BACKUP_SCHEDULE_ENABLED. File replicas and encrypted database snapshots are separate. Native PostgreSQL dump/restore requires matching client tooling and tested engine compatibility; no live restore-overwrite command is provided here. Retain independent keys and metadata archives. Proposed RPO/RTO values are uncommitted targets, not current guarantees.

Rollback: retain previous compatible image/config and old routes; stop new admission for execution/schema changes; let active sends finish or classify uncertain outcomes; switch web/workers consistently, keep singleton session ownership; preserve new audit/action records; use forward-compatible migrations. Do not revert the database schema blindly or resend queued work merely to clear the screen.

## Verification and documentation publishing

Existing checks, from appropriate directories:

```powershell
python manage.py check --settings=TeleStore.settings_test
python -m pytest -q
# frontend/
npm.cmd run type-check
npm.cmd run lint
npm.cmd run test
npm.cmd run build
```

Discovery baseline recorded 228 Python tests and 6 frontend tests passing, TypeScript and Django check passing. Those results are not live provider validation. Add browser journeys for refreshed/deep links, session expiry, receipt offset recovery, private/public sharing, restore-private, denied operator actions, unknown provider result and stale command previews. Add component stories for zero/long/large data and all async states. Use screenshots at 390/768/1440 plus manual zoom/keyboard/SR checks; chart data must have table equivalents.

Proposed documentation sidebar:

1. Get started: overview, requirements, console first file, Python quickstart, HTTP quickstart.
2. Understand: file/access model, job/attempt/receipt/outbox, transport selection, recovery/retention, limitations.
3. Build: uploads/resume/wait, retrieve/ranges, share/revoke, text/JSON/images/remote ingestion, errors/retries.
4. Reference: versioned HTTP, current compatibility routes, Python signatures/exceptions, settings/feature flags.
5. Deploy: single host, proposed multi-host, Local Bot API, session topology, migrations/static paths, rollback.
6. Operate: observe/alert/control permissions, runbooks, backup/restore drills, retention/cost/privacy, release notes.

Every task guide has goal, prerequisites, minimal steps, expected result, failure recovery, access/security implications and next step. Embed source/version links, note implemented versus proposed, run code blocks through syntax/signature checks, publish schema/examples together. The documentation is the integration contract and maintenance tool, not campaign prose.
