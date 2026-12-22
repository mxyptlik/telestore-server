# TeleStore continuation checklist

Updated 2026-10-23. Latest owner correction: simple consumer file storage, like OneDrive/Terabox, plus a developer SDK. Keep prose minimal. User authorized actual build and subagents; real integration now exists.

## Canonical frontend consolidation

- [x] Audit former functionality and record [parity](../../development/FRONTEND.md).
- [x] Restore real personal usage/activity in the current design before removal.
- [x] Remove former templates/static UI, unused screens, prototypes, rejected assets and obsolete tools/captures.
- [x] Stop obsolete preview/harness servers; keep current built app on8010.
- [x] Root PRODUCT/AGENTS/README and canonical frontend/brand/style paths documented.
- [x]299 backend/63 frontend tests; type/lint/build and migration-drift checks pass.
- [x] Current sign-in/sign-out, files, keys, usage/redirect and mobile auth/usage layout inspected.
- [ ] Remaining owner observability and authorized provider/deployment checks below.

## Historical design revision

- [x] Re-read existing routes, file page, shell, docs, settings and API types.
- [x] Render unchanged incumbent frontend with offline fixtures; inspect current files UI.
- [x] Re-inspect Typesafe visual reference.
- [x] Replace Switchboard identity and lifecycle-led consumer UX.
- [x] Create file-first interactive preview, separate SDK docs and admin.
- [x] Rewrite main plan, backlog, design system and short campaign direction.
- [x] Complete revised desktop/mobile interaction and layout checks.
- [x] Fresh review ship verdict received; mobile upload/metadata findings resolved. Validation/handoff updated.

## Production implementation

See [BUILD-STATUS.md](BUILD-STATUS.md). F01-F09 and web F13 implemented; F10-F12/F14 partial.

- [x] Real shell/library/upload/organization/sharing/Trash/settings/keys/docs.
- [x] Owner analytics, signup/activity/completion/request/stream sensors and heartbeat.
- [x] Audited, versioned, idempotent confirmed-failure retry through durable outbox.
- [x] Backend299/frontend63 tests; type/lint/build and migration drift checks.
- [ ] Finish mobile/dark visual confirmation and browser lifecycle.
- [ ] Verify live provider workflow in authorized staging.
- [ ] Independent synthetics, traces/export, collector gaps, rollups, alert delivery.
- [ ] Detailed backups/deployments and further guarded commands.
- [ ] Load/error/restore/rollback drills and deployment.

Read README.md → PRODUCT.md →03-REVAMP-PLAN.md →07-IMPLEMENTATION-BACKLOG.md. Consult architecture/gaps for integration. Do not repeat broad discovery, inspect secrets or perform live Telegram operations to continue the plan. Update this checklist and root REVAMP_HANDOFF.md after substantive work.

## Owner/admin and handoff update2026-10-21

- [x] Add canonical logo, favicon/ICO/touch variants and connect preview.
- [x] Document owner/superadmin-only platform console and ordinary-user separation.
- [x] Specify signups, active users, processed files/bytes and required backend instrumentation/rollups/APIs.
- [x] Add AGENT-START-HERE.md with missing-backend implementation protocol.
- [ ] Production F10–F12: implement and verify those metrics/controls; initial real implementation exists; full monitoring/additional commands remain.

## Functionality test follow-up

- [x] Normal signup/login/logout, invalid credentials, refresh and customer ownership checked in real browser.
- [x] Search/nested rename/filter/sort/star/share, profile/dark settings, owner gate and mobile drawer checked.
- [x] Fixed invalid API emails, renamed Trash names, filter empty feedback and stretched notices.
- [x]294 backend/55 frontend tests; type/lint/build pass.
- [ ] Real worker/provider completion and staging download/restore remain.

Evidence: [functionality report](evidence/functional-qa/REPORT.md).

## Developer/self-hosting follow-up

- [x] Public Developers hub; landing route distinct from SDK Docs.
- [x] Self-hosting and contributing guides in website and repository.
- [x] Canonical SDK/upstream GitHub links; configurable fork URL and Docker build arg.
- [x]60 frontend tests; type/lint/build and desktop/mobile checks.
- [x] Add root MIT licence and confirm mxyptlik/TeleStore as the canonical project repository.
- [ ] Verify the intended repository is publicly accessible before release.
- [ ] Run deployment guide in authorized real infrastructure; commands source-checked only.

Evidence: [developer hub](evidence/developers/README.md).

## Homepage FAQ — 22 October 2026

- [x] Add concise, accessible six-question accordion to the canonical landing page.
- [x] Verify Enter/Space, exclusive expansion, developer link and responsive containment.
- [x] Type/lint,10 existing regression tests and production build pass.

## October 22 correction (supersedes earlier discovery/SDK tasks)
- [x] Remove all permission UI and public role/endpoint catalogue topics.
- [x] Revert unrequested SDK 0.3 changes; retain the existing 0.2 client.
- [x] Keep current-user permission IDs and server enforcement, without endpoint descriptors.
- [x] Add owner-only backup controls backed by persisted runs.
- [x] Add forgot/reset-password flow; configure SMTP and trusted origin per deployment.
- [x] Remove unsupported customer email-notification switch; preserve stored preference compatibility.
- [ ] Customer notifications: agree events/channels and implement delivery/persistence before adding a UI.
- [ ] Incident thresholds and automatic resolution: define and test producers separately; see docs/guides/INCIDENTS.md.
- [ ] MCP and SDK simplification remain proposals requiring agreed implementation scope.


## Dining-room backup registration — October 23
- [x] Register configured destinations during new/existing room assignment, including existing membership repair.
- [x] Share registration behavior with room-scoped backup; preserve disabled/additional destinations.
- [x] Add repeatable migration to backfill existing missing registrations.
- [ ] Apply migration 0019 with normal deployment migrations on each installation.


## Repository organization — October 23
- [x] Move backend tests into tests/<app>/; retain all prior test cases and network isolation.
- [x] Move frontend tests into frontend/tests/; fix imports/mocks and source alias configuration.
- [x] Move SDK to sdk/python/; preserve public API, repair editable install and test standalone.
- [x] Convert loose maintenance scripts to explicit tested Django commands.
- [x] Group documentation and generated reports; update links and agent instructions.
- [x] Verify 340 backend/SDK tests, 71 frontend tests, 62 standalone SDK tests, type/lint/build, Django and migration checks.
- [ ] Optional runtime directory consolidation: separate maintenance task with stopped services and configured-path migration. Current runtime files intentionally remain in place.

## Open-source README refresh — October 23
- [x] Rewrite root/component README onboarding for contributors and self-hosters.
- [x] Add maintainer-approved MIT notices at the root and in the SDK.
- [x] Align website source links and SDK metadata with mxyptlik/TeleStore.
- [x] Preserve font licences and label historical QA records as snapshots.
## December 12 release gates

- [x] Checkpoint room provisioning and add a recovery command. Offline tests cover failure after primary-channel creation and reuse of a channel after a lost response.
- [x] Enforce database-level uniqueness for nonblank normalized emails and stop migration on legacy collisions.
- [x] Default API uploads to durable staging and make SDK acceptance replayable by UUID, creating API key, filename and content digest.
- [ ] Run `python manage.py check_account_emails` on the intended deployment database before applying migrations.
- [ ] Keep the legacy direct-upload opt-in disabled for the launch deployment.
- [x] Start the packaged topology with PostgreSQL, Redis, both workers and Beat. Verify a transfer with an offline provider and restore an encrypted PostgreSQL backup into a fresh database.
- [ ] Exercise upload, download, byte verification, worker interruptions and restore on disposable Telegram storage. Measure memory, thread and disk recovery after interrupted transfers.
- [x] Match the advertised GitHub branch tips to the locally inspected history using authenticated read-only access.
- [ ] Resolve historical credential and database exposure before changing remote visibility. Verify the exact public refs and published source and SDK artifacts.

## December 16 release gates

- [x] Map the server, web client and SDK paths and pass the 200-case PostgreSQL matrix, including 75 edge cases. See the [case ledger](DURABILITY-CASES.md).
- [x] Verify Telegram Bot API and Telethon transfers with synthetic files. Verify queued work survives worker unavailability and verify recovery from a live replica.
- [x] Verify the staging PostgreSQL database has zero user rows immediately following migrations and before creating the isolated test fixture.
- [x] Publish and verify anonymous Git access to the new MIT-licensed server and Python SDK repositories. Publish SDK 0.2.0 and verify anonymous wheel and source archive downloads and clean installs.
- [x] Rehearse the published Procfile processes and nginx configuration over trusted HTTPS. Verify zero users and closed registration before creating a synthetic test account, then round-trip an actual multi-chunk upload through the proxy.
- [x] Verify that web liveness stays available while database readiness fails before migrations and during a PostgreSQL outage, then recovers after restart.
- [ ] Provision a fresh database on the intended hosting platform. Verify zero account rows after migrations, disable password and Google registration, and validate HTTPS and deployment settings on that platform.
- [x] Round-trip the exact 2 GiB boundary through the packaged stack and local simulator. Measure concurrent cancellations and verify fencing after terminating a worker during provider I/O.
- [x] Round-trip the exact 2 GiB boundary with the published Python SDK through the packaged stack and nginx over trusted HTTPS, using a simulated provider.
- [x] Verify recovery from a real Telegram send whose acknowledgment was discarded, and test that late worker replies and overlapping receipt lookups publish one result.
- [x] Rehearse an S3-compatible staging outage and verify retained bytes, bounded pre-send retry, and cleanup in the original storage domain.
- [x] Verify that duplicate offsite database backup keys preserve the existing archive and the new local copy, including multipart S3 uploads.
- [ ] Validate the target proxy and measure actual Telegram performance at the hosted upload limit and expected concurrency. Repeat the cancellation and worker-interruption drills against the intended deployment.
- [ ] Finalize hosted-service disclosures and provider terms review before accepting customer files.
- [ ] Confirm revocation for any historical Telegram sessions and rotation for exposed credentials. Keep the legacy repository private.

## Stage 1: fast uploads — 19 December 2026

- [x] Parallel, out-of-order resumable chunks with durable range tracking, idempotent retries, range listing and complete-and-verified finalize; old sequential protocol unchanged.
- [x] Shared adaptive (AIMD) controller in the SDK and web app with a common golden trace.
- [x] Web app: start sending immediately (streamed SHA-256), resume after refresh, unfinished-upload prompt, folder upload, upload panel states, speed/ETA, pause/resume.
- [x] SDK parallel uploads with `parallel=False` and `max_parallel_chunks` escape hatches (ships in the next SDK release; version not bumped).
- [x] FloodWait backoff for Telegram part uploads with mocked tests.
- [x] Duplicate skip check behind `UPLOAD_DEDUP_CHECK_ENABLED` (default off).
- [x] Offline benchmark `tools/bench_upload.py`.
- [ ] Measure a real 1 GB upload end to end (first byte, MB/s, total) on the hosted proxy, sequential versus adaptive.
- [x] Per-user cap for parallel chunk threads on the web server (`UPLOAD_USER_MAX_PARALLEL_CHUNKS`).
- [ ] Raise `TELEGRAM_SESSION_TRANSFER_CONCURRENCY` only after measuring FloodWait on a real account; consider a session pool.
- [ ] Decide whether to build true storage deduplication (reference counting across purge, replica removal and restore).
- [ ] Release the SDK with the parallel upload options.
