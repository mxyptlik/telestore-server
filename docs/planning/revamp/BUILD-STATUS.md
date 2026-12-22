# TeleStore build status — 23 October 2026

The December 16 durability pass ran the 200-case PostgreSQL matrix and exercised live Telegram transfers and replica recovery with synthetic data. See the [case ledger](DURABILITY-CASES.md) and [hosted-release gates](TODO.md#december-16-release-gates). Earlier checkpoints and linked screenshots are historical working records.

Actual React/Django implementation. Source is grouped into local commits and remains undeployed. `frontend/` is the sole web client. Former templates, unused screens, prototype apps and rejected assets are removed; see [parity/cleanup](../../development/FRONTEND.md).

## Frontend consolidation — completed

`frontend/` is now the only frontend. Removed Django UI templates/static scripts, unused React home/analytics screens and adapter/types, old concept/harness apps, rejected motion/artwork, obsolete screenshots/tools and duplicate design state. Stopped the obsolete prototype servers. Shared active component styles are in `components.css`; the approved theme is `app.css`. No runtime data, SDK or Git roots were removed.

Closed the personal-usage parity gap before removal: real owner-scoped inventory totals, today/7-day/30-day file additions, UTC daily chart, complete MIME breakdown and recent-file links/API-key source. `/dashboard/analytics/` redirects to `/dashboard/usage/`; legacy JSON APIs and successful legacy auth POST redirects remain compatible. [Parity record](../../development/FRONTEND.md).

Latest checks: **299 backend tests; 63 frontend tests across 14 files; type-check, lint, production build and migration-drift check pass.** Browser verified current sign-in, sign-out, files, API keys, usage data, old analytics redirect and mobile usage/auth layouts. Actual narrow viewport width312px, document scrollWidth300px. [Evidence](evidence/consolidation/README.md). Live-provider release checks remain pending; this cleanup does not complete the remaining owner observability backlog.

## Developer hub follow-up

[Developers](http://127.0.0.1:8010/developers/) now covers self-hosting, source, contributions and SDK integration. New [self-hosting](../../guides/SELF_HOSTING.md) and [contributing](../../../CONTRIBUTING.md) guides are also public web topics. GitHub defaults to SDK-declared upstream TSavage101/TeleStore; forks configure VITE_REPOSITORY_URL.60 frontend tests, TypeScript/lint/build pass; desktop/mobile links and layout verified. [Evidence](evidence/developers/README.md). Add the missing root LICENSE and verify canonical repository visibility before public release.

## Run and inspect

[Landing](http://127.0.0.1:8010/landing/) · [Files](http://127.0.0.1:8010/files/uploaded/) · [Public SDK docs](http://127.0.0.1:8010/docs/client-library/) · [Owner](http://127.0.0.1:8010/owner/).

From TeleStore, build `frontend` with `npm run build`, then run `python tools/run_build_preview.py` using the workspace virtualenv. This launcher migrates only its isolated `.build-preview/preview.sqlite3`, seeds generated file metadata and blocks external provider network. It does not prove Telegram delivery.

Disposable loopback QA accounts: `owner@example.invalid` (superuser) or `alex@example.invalid` (customer), password `LocalPreview!2026`. Never reuse these credentials or launcher in production.

## Delivery state

| Slice | State | Implemented / limit |
|---|---|---|
| F01 | Implemented | Session/CSRF/role/preferences contracts; preserved SDK/storage routes; durable receipt recovery. |
| F02 | Implemented | File-first shell, private/owner route guards, mobile drawer, transfer isolation on account change/logout. |
| F03 | Implemented; provider verification pending | Global two-upload queue, resumable offset recovery, bounded retries, ambiguous-finalization protection, real listing and safe previews. |
| F04 | Implemented | Real sharing/expiry/revoke/Trash/restore integration; backend permission/signing preserved. |
| F05 | Implemented | Folder model/API/migration, owner/cycle/duplicate validation, empty-only delete including retained Trash; metadata rename/move/star. |
| F06 | Implemented | Folder/deep-link navigation, create/rename/delete, inspector rename/move/star. Destination list capped at1000 with explicit truncation. |
| F07 | Initial scope implemented | Query/type/sort, signed keyset cursor,10k fixture, grid/list, bulk Trash/per-item outcomes. Advanced date UI and bulk move remain. |
| F08 | Implemented | Public task docs, real SDK examples, create/reveal/revoke keys and inline load retry. |
| F09 | Initial scope implemented | Real profile/password/session APIs, usage, light/dark/system/motion settings. Preferences persist per authenticated session, not across devices. No invented quota. |
| F10 | Partial | Real signup/current rolling active accounts, deduplicated upload completion, inventory, HTTP/stream minute sensors, queue heartbeats and owner APIs. Full observability remains below. |
| F11 | Partial | Owner overview/users/signup chart/storage/jobs/traffic/downloads/services/incidents. Detailed backups/deployments and independent alert channel remain. |
| F12 | Partial | Audited preview/execute retry, version CAS, expiry, idempotency, durable dispatch. Only confirmed-failed local staged uploads; uncertain outcomes/S3/other controls require separate domain work. |
| F13 | Web implemented | Actual landing, original logo/favicon pack, local licensed Geist fonts, reduced-motion support. Current production assets and campaign direction retained; rejected assets removed; no publication. |
| F14 | Partial | Tests/type/lint/build pass; final responsive visual confirmation, provider/deployment/load/error/restore/alert drills remain. |

## Functionality test follow-up

[Full report](evidence/functional-qa/REPORT.md): normal signup/login and search verified in real browser;4 defects fixed.294 backend/55 frontend tests pass. Mobile drawer and auth layouts plus dark settings now checked. Generated upload receipt77/77 confirmed, provider job remains pending because local worker is offline. Live-provider release gates remain.

## Validation

- Backend: `python -m pytest -q` — **299 passed**, isolated database/provider network blocked.
- Frontend: `npm test -- --reporter=dot` — **63 passed**,14 files; React Router future-flag notices and a pre-existing React18 fetchPriority warning.
- `npm run type-check`, `npm run lint`, `npm run build` pass.
- `python manage.py makemigrations --check --dry-run --settings=TeleStore.settings_test`: no drift.
- Real built browser: owner sign-in/shell/analytics, public landing, folder create, persisted rename/move after reload, share create/revoke. Captures: `evidence/build/files-desktop.jpg`, `files-mobile.jpg`, `landing-desktop.jpg`. Mobile width390 had no horizontal document overflow (scrollWidth378). Drawer keyboard focus/trap/Escape/restoration also has a passing regression test.
- Final browser automation encountered a stalled native confirmation. Trash browser lifecycle and final interactive mobile/dark approval were not completed. Independent source review identified contrast/mobile-focus defects; corrected token pairing, docs light scope and drawer focus/inert/Escape/restoration. Final visual confirmation remains a release gate.

## Next agent: execute in order

1. Read this file, `AGENT-START-HERE.md`, `operations/README.md` and F10–F14 acceptance. Review actual Git diff. Discovery source hashes are historical and expected to differ; preserve original evidence.
2. Finish one batched desktop/mobile/dark visual confirmation: drawer entry/trap/Escape/restoration, file selection/context menus, docs brand, settings/owner. Keep the approved file-first direction; no new design discovery.
3. In explicitly authorized staging, verify resumable upload → authoritative success → authenticated download/range → share/expiry/revoke → Trash/restore. Current local QA blocks providers.
4. Implement independent broker/provider synthetics, tracing/export, collector outage/gap tracking, percentile latency and independent alert delivery/burn-rate tests. Preserve `not_collected` until real sources exist.
5. Add durable daily/hourly rollups and historical active-user buckets if required. Current active users are rolling distinct accounts from latest qualifying action; no historical DAU chart. Completion timing begins at collection coverage; never guess a historical backfill.
6. Add detailed backup/deployment pages and other owner commands using domain services with authorization, preview, versioning, idempotency and audit. Never blindly resend an uncertain provider outcome.
7. Complete load/error drills, restore/rollback rehearsal, release configuration and deployment. Update TODO and this file after every slice.

## Deployment / rollback

Build frontend; migrate **before traffic**: core0018 and operations0001–0005. Restart web/workers together so completion signals load. Run Beat and workers consuming default plus TELEGRAM_SESSION_QUEUE. Beat schedules queue heartbeats every30s and request/stream pruning daily (90-day retention). Heartbeat proves queue consumption, not every process/provider availability.

Follow existing deployment/static/secrets configuration; never put keys in Vite assets. Roll back routes/UI/web/workers together; additive tables may remain. Do not unapply migrations under instrumented processes. Reversing folder migration loses organization metadata; snapshot first. No production migration, deployment or live provider mutation performed here.

## Homepage FAQ — 22 October 2026

- Added a six-question “We give a FAQ” section before the final signup CTA, plus a footer anchor. Typesafe's FAQ informed the spacious heading and ruled accordion rows; answers describe actual TeleStore capabilities.
- Covers storage, private files, share links, Trash, Python SDK and self-hosting. One answer opens at a time; buttons expose expanded state and labelled answer panels. Enter/Space and mobile layout verified in the built app.
- TypeScript and lint pass;10 existing route/developer-page regression tests pass; production build succeeds. No backend changes.
- Desktop/mobile captures and verification: [FAQ evidence](evidence/faq/README.md).

## Scope correction — October 22, 2026

Supersedes earlier role-catalogue / SDK 0.3 completion notes: permission panels, public role/endpoint documentation, alias/catalogue APIs and SDK additions were removed. SDK remains 0.2.0 with its established API. Internal enforcement remains; only authenticated current-user identity includes personal permission IDs. Internal tokens are automation credentials, not account roles.

Owner backup controls use real persisted runs and queue dispatch. Password recovery adds email request and token reset screens; production requires configured trusted origin and SMTP. No customer notification feed or delivery API exists, so no inbox or nonfunctional email switch is shown. Existing owner Telegram incident delivery remains. Incident criteria and current coverage limits are in docs/guides/INCIDENTS.md.

Verification: 329 backend/SDK tests and 71 frontend tests pass; type-check, lint, production build and migration drift checks pass. No deployment or provider action performed.


## Dining-room backup registration — October 23, 2026

Signup/room assignment now registers the room’s configured backup channel as a BackupDestination. Existing memberships repair a missing registration too. The legacy room-specific backup entry point uses the same helper. Existing disabled destinations and extra destinations are preserved; primary channels and room membership/capacity rules are unchanged.

Migration 0019_register_room_backup_destinations backfills missing registrations for existing rooms. Apply through the normal deployment `python manage.py migrate`; it only adds missing metadata rows and performs no provider calls or file copies. Its reverse is a no-op so rollback does not erase potentially active policy. Rooms without a backup channel still require operator configuration. After a manual room backup-channel change outside assignment, register the new destination through existing admin configuration; this slice adds no implicit failover or deletion of prior destinations.

Validation: 6 focused registration/backfill tests and all 335 backend/SDK tests pass. Migration drift and diff whitespace checks pass. Tests use isolated databases and mocked provider copying; no live database migration or Telegram copy was performed.


## Repository organization — October 23, 2026

Backend tests moved to tests/<app>/ with absolute application imports; legacy tests.py modules now have descriptive names. Frontend tests moved to frontend/tests/ with shared @/ source aliases in Vite and TypeScript, and lint/type-check include both locations. Python SDK moved to sdk/python/ and its manual example to examples/list_files.py. Public package/API/version remain telestore 0.2.0. The workspace editable install was repaired to the new source path.

Documentation is grouped under architecture/, guides/, development/, planning/ and archive/; links, installation instructions, SDK examples and agent entry points were updated. Generated PDFs moved to artifacts/reports/. Loose bot/channel scripts became explicit management commands; five regression tests cover command import isolation, explicit target updates and failure behavior. No management mutations were executed against live data.

Database/session/staging/scheduler paths, repository roots, Django app labels, migration modules, Celery task identifiers and frontend build/preview locations remain unchanged. No runtime data migration or deployment occurred. See docs/development/REPOSITORY_LAYOUT.md for directory conventions and commands.

Validation: all 335 prior backend/SDK tests retained and pass, plus 5 new maintenance tests (340 total); all 71 prior frontend tests retained and pass; standalone SDK 62 tests pass. Normal installed SDK import resolves to sdk/python/telestore. Offline SDK guide checker passes after its relative source path update. Type-check/lint/build, Django checks, migration drift and diff whitespace checks pass. Current root/guide/development/SDK local Markdown links resolve. Live-provider system tests remain separate release work.

## Local commit series — October 23, 2026

Work is grouped into SDK relocation, backend implementation/tests, canonical frontend/legacy UI removal, and documentation/handoff commits. No push or deployment performed. Latest validation remains 340 backend/SDK tests, 71 frontend tests, 62 standalone SDK tests, type/lint/build, Django checks and no migration drift. Runtime credentials, sessions, databases and staged content remain excluded.


## Public documentation and licensing — October 23, 2026

The maintainer selected mxyptlik/TeleStore as the canonical repository and MIT for the whole project. Root/component READMEs now cover product tasks, source installation, isolated preview versus real provider deployment, contribution/testing, current limitations and third-party notices. Root and SDK LICENSE files are present; frontend package metadata declares MIT and font OFL notices are retained. Website source links and SDK project metadata use the confirmed repository. SDK APIs and dependency versions are unchanged.

Validation: local README/contributor links resolve; 71 frontend and 62 standalone SDK tests pass; TypeScript/lint/production build pass. A freshly built SDK wheel includes the MIT licence and correct repository metadata. Validation output stays in ignored .secrets/. No package publication, push or deployment was performed.


## Google sign-in preparation — October 23, 2026

Existing Google ID-token verification, account provisioning and session login are reused. Both account screens now show a disabled pending Google option without a configured frontend ID; configured builds retain the existing real Google Identity Services button and callback. No fake ID or bypass was introduced. Supply matching frontend/backend client IDs, rebuild and restart to activate real Google authentication. See frontend/README.md.

Validation: all 75 frontend tests and 11 existing Google-auth backend tests pass; type-check, lint and production build pass. The previously running loopback preview was restarted, returned HTTP 200 and was then shut down at the maintainer’s request. No live OAuth sign-in was attempted without a real client ID.
## December 12 launch repair pass

The repair pass added regression coverage for bounded browser upload chunks and receipt quotas, upload scheduling and idempotency, abandoned receipts, Telegram session release, S3 staging, download validators, account management, recoverable room provisioning, alert delivery and browser recovery.

The final SQLite suite passed 377 tests and four subtests. The full PostgreSQL 16 run with Psycopg 3 passed 376 tests and four subtests. A subsequent PostgreSQL run passed 105 targeted authentication and file tests after the last changes. The frontend suite passed 78 tests with the updated Vite and Vitest versions. The frontend built successfully. npm audit and the audit of pinned Python dependencies reported zero known vulnerabilities. The Python SDK wheel and source distribution built successfully.

The final Docker image started with PostgreSQL 16, Redis, both worker queues and Beat. A transfer through the packaged web service and Celery worker returned matching upload and download SHA-256 digests using an offline provider. The image’s PostgreSQL 16 tools restored both a native dump and a snapshot created and decrypted through the application backup command. A separate end-to-end run needs an authorized Telegram test account. Verify file hashes through browser and SDK, then exercise restore and measure resource use after interruption.

An authenticated read verified that the three live GitHub branch tips match the cached refs that reach historical Telegram session or database objects. The advertised repository denied anonymous Git access. Before changing visibility, verify credential revocation and review the exact history and release assets intended for publication.

The read-only `check_account_emails` command was exercised on the pre-migration schema on SQLite and PostgreSQL 16. The regression verifies that it returns account IDs for collisions, leaves account records intact, and agrees with the migration guard. The intended deployment database still needs this preflight.

## Stage 1: fast uploads — 19 December 2026

Local branch `feat/stage1-fast-uploads` (not pushed or deployed). Goal: uploads that start at once, use the connection fully and survive refreshes, without breaking SDK 0.2.2/0.2.3.

- **Server.** Resumable receipts can opt in to parallel, out-of-order chunks (`"parallel": true` at creation; `UPLOAD_RESUMABLE_PARALLEL_ENABLED`, `UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS`=3, `UPLOAD_RESUMABLE_CHUNK_LEASE_SECONDS`). Received ranges are stored durably on the receipt with compare-and-swap; duplicates are idempotent, overlaps/in-flight ranges/over-limit writes are refused with `Retry-After`, finalize requires full coverage plus SHA-256 (browser may send the digest at finalize). New: receipt GET, unfinished-receipt listing, discard (DELETE). Migration `core/0023`. Sequential receipts and the 0.2.x protocol are unchanged and replayed in tests.
- **Adaptive controller** (same rules and golden trace in `sdk/python/telestore/adaptive.py` and `frontend/src/lib/adaptiveUpload.ts`): start at 2 chunks, +1 per ≥10 % throughput gain up to 6 and the server limit, step down on latency rise, halve on errors/timeouts/429/5xx with jittered backoff or `Retry-After`, chunks sized for 2–5 s within [1 MiB, server max].
- **SDK (next release, version unchanged).** Thread-pool parallel resumable uploads, `parallel=False` / `max_parallel_chunks` / `progress`, sequential fallback for old servers, gap-only resume.
- **Web app.** Streams SHA-256 while sending (hash-wasm), parallel chunks with one per-tab budget, resume after refresh (localStorage), “You have N unfinished uploads” with discard, folder upload (picker and drag-and-drop, folders recreated via the existing API), upload panel with queued / uploading / uploaded – saving to storage / done / failed states, per-file and total progress, speed, time left, pause/resume per file and all, one polite live region.
- **Duplicates.** Only a skip check behind `UPLOAD_DEDUP_CHECK_ENABLED` (default off); web app asks only for files ≤ 64 MiB. Real shared storage was not built: `StoredFile.file_id` is unique and purge/replica removal/restore delete Telegram messages per file, so sharing would need reference counting across those paths.
- **Telegram.** FloodWait during large part uploads now pauses all part workers and resends (`TELEGRAM_FLOOD_WAIT_MAX_SECONDS`, `TELEGRAM_FLOOD_WAIT_MAX_EVENTS`). Default session concurrency stays 2 until measured on a real account; no session pool.
- **Bench.** `tools/bench_upload.py` (offline simulation; live mode only against a server you run). Simulated 1 GiB over 200 Mbit/s with a 40 Mbit/s per-connection ceiling and 120 ms RTT: sequential 233 s (first chunk after 2.6 s of hashing), adaptive 78 s (first chunk immediately), 3.0×. A link one connection already fills shows no gain and no loss. These are model numbers, not measurements.

Validation (SQLite): `python -m pytest -q` 597 passed, 12 skipped (baseline 520/11); standalone SDK 125 passed (baseline 100); frontend 119 tests in 21 files (baseline 86/17); type-check, lint, build, Django check, migration drift and container-context checks pass. PostgreSQL 16 (disposable loopback container): 607 passed, 2 skipped, including the threaded view-level parallel-chunk test that is skipped on SQLite.

Open: measure real 1 GB uploads on the hosted proxy; per-user server cap on parallel chunk threads; release the SDK; Stage 2 (splitting) not started.
