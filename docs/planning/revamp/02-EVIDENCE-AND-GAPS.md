> Product framing: familiar file storage for people, plus a developer SDK. This document is architecture/engineering evidence; use03-REVAMP-PLAN.md for current UX. The rejected Switchboard proposal does not apply.

# Evidence, discrepancies and unresolved product questions

Recorded 2026-10-20. This is a discovery register for planning, not a completed security audit or permission to change runtime behavior. “Source-confirmed” means static code supports the observation; live behavior is separately identified. Preserve the existing production source during this phase.

## 1. Product truth that design must preserve

| ID | Fact | Source authority | Consequence for future work |
|---|---|---|---|
| T01 | Files default private; access is checked before delivery | `core/models.py::StoredFile`, `files/views.py::can_access_file` | A URL alone must not be advertised as an anonymous share |
| T02 | Browser receipt completion and provider completion are different | `files/views.py::complete_resumable_upload`, `check_upload_status` | Separate browser byte progress from queued/provider/confirmed phases |
| T03 | Accepted job truth survives broker/result-backend uncertainty | `core/upload_execution.py::publish_outbox_entry`, `files/views.py::check_upload_status` | “Dispatch delayed” is not “file lost”; keep stable job lookup |
| T04 | Unknown provider outcome needs reconciliation | `mark_attempt_unknown`, `reconcile_unknown_attempts`, `core/tasks.py::reconcile_unknown_upload_outcomes` | Do not offer blind retry or equate elapsed timeout with failure |
| T05 | Normal deletion is recoverable and revokes shares | `core/recovery.py::soft_delete` | Label move-to-bin and explain recovery deadline |
| T06 | Restoration is private, with owner deadline and staff rules | `core/recovery.py::restore` | Successful restore must not reactivate old public links |
| T07 | Purge eligibility depends on expiry and retention policy | `core/recovery.py::purge`, `files/recovery_views.py::metadata` | Use authoritative eligibility; do not enable purge from client clock alone |
| T08 | Replica deletion requires a verified survivor and records suppression | `core/recovery.py::remove_replica` | Explain future backup suppression and current copy status |
| T09 | One session file has one owner process | `core/telegram_utils.py::SessionFileLock`, `TelegramUserSessionOwner` | Deployment scale/health must reflect actual session topology |
| T10 | Current account permissions are user ownership and staff checks | `authentication/views.py`, `files/recovery_views.py` | Organizations, fine-grained operators and key scopes require new server policy |
| T11 | Feature policy is startup configuration | `core/features.py`, `TeleStore/settings.py` | A live switch UI cannot be represented as supported today |
| T12 | Backup schedules default off and promotion is blocked | `TeleStore/settings.py`, `core/backup.py` | Do not promise automated disaster recovery from model presence |

## 2. Documentation and experience discrepancies

| ID | Source-confirmed observation | Evidence | Planning implication |
|---|---|---|---|
| G01 | Docs call view URLs public without the required sharing step | `frontend/src/pages/DocsPage.tsx:54`, `:148`; SDK `telestore/models.py::UploadedFile` docstring | Correct descriptions/examples together; test private URL access and explicit sharing |
| G02 | Docs call normal deletion permanent | `frontend/src/pages/DocsPage.tsx:87`, `:207` versus `core/recovery.py::soft_delete` | Distinguish bin, restore, extra-copy removal and purge in copy and API reference |
| G03 | Landing example accesses `.content_type` on a bytes-returning SDK call | `LandingPage.tsx:259` versus SDK `TeleStoreClient.download` | Executable examples must match real return types |
| G04 | Landing example response uses a path order different from actual routes | `LandingPage.tsx` example response versus `StoredFile.view_url` | Generate reference URLs from actual route contracts |
| G05 | Static frontend docs point at 0.1.0, while local package version is 0.2.0 | `DocsPage.tsx:36`, SDK `pyproject.toml`, `__init__.py` | Distinguish local source version and verified published release before changing install claims |
| G06 | API key copy says scoped; model has no granular scope/expiry policy | `ApiKeysPage.tsx:167`, `core/models.py::APIKey` | Owner credentials are current fact; scope/expiry are proposed backend features |
| G07 | Dashboard storage percentage uses a 2 GiB denominator without an account-quota model | `core/views.py:24` | Show measured bytes; add explicit quota policy or remove percentage claim |
| G08 | Analytics response names API calls/bandwidth but derives data from StoredFile rows | `core/views.py::analytics_page_json` | Preserve useful upload summaries, add separate measured request/egress telemetry |
| G09 | “Recent logs” include a fabricated 201 per created file; average latency is N/A | `core/views.py::analytics_page_json` | These are upload records, not request logs; do not turn them into trace metrics |
| G10 | SDK broad download docstring suggests bounded memory universally | `TeleStoreClient.download` returns `b''.join(...)` without destination | Recommend destination streaming for large content; show bytes/Path signatures accurately |
| G11 | Older gateway plan status conflicts with implemented adapter/tests | `docs/planning/LOCAL_BOT_API_GATEWAY_PLAN.md`, `tests/core/test_telegram_transfers.py`, `telegram_utils.py` | Adapter implemented; external installation and live behavior still unverified |
| G12 | Some older architecture text says direct option unwired | `docs/architecture/SYSTEM_DESIGN.md` versus `files/views.py::wants_direct_upload`, hardening test | Resolve by executed path and current tests, not the newest-looking prose alone |
| G13 | Login history is an empty array; email-notification preference has no delivery workflow found | `authentication/views.py::settings_json_view`, preference update | Do not populate fictional history or imply email alerts are operating |
| G14 | Stored preferences are session-based; theme store and global entrance helper use other state | `settings_preferences_update_view`, `uiStore.ts`, `App.tsx`, `lib/ui.ts` | Define one consistent persistence and effective-motion/theme policy |
| G15 | React routes overlap Django-rendered legacy auth routes | `App.tsx`, `authentication/urls.py`, `signup_view`, `login_view` | Test direct navigation, refresh and hosted build to avoid two different auth experiences |

## 3. Runtime gaps that affect feasible UX

These are targeted static observations. Do not present them as a reproduced exploit or a full correctness review.

| ID | Observation | Evidence | What must be resolved |
|---|---|---|---|
| R01 | Receipt routes are absent from `ROUTE_FEATURES`, although current browser uses them | `core/features.py::ROUTE_FEATURES`, receipt views and `UploadedFilesPage` | Verify/enforce dashboard-upload disable policy across creation/completion; decide accepted receipt behavior |
| R02 | Chunk transport catches errors and rereads offset without a bounded retry/permanent-error decision | `frontend/src/lib/api.ts::uploadResumableFileWithProgress` | Bound retries, classify HTTP/network failures, stop on expiry/auth/permanent validation failures |
| R03 | UI creates all selected uploads immediately | `UploadedFilesPage.tsx::queueFiles` | Add browser queue/backpressure without promising server priority or unimplemented admission policy |
| R04 | Transfer state is page-owned; unmount aborts active local work/polling | `UploadedFilesPage.tsx` cleanup | A persistent transfer centre requires a durable job discovery/list contract and global state ownership |
| R05 | No server cancellation/pause endpoint exists | `files/urls.py` | Use stop sending/stop waiting language; full cancellation needs a defined server lifecycle |
| R06 | Retry existence checks use local `os.path.exists(staged_path)` | `files/views.py::retry_upload_job`, requeue command | S3 staged keys need backend-aware retained-source verification before advertising retry availability |
| R07 | Several declared admission/retention/retry settings have no runtime references outside settings in the targeted search | `UPLOAD_*PENDING_LIMIT`, `UPLOAD_STAGING_MAX_BYTES`, `UPLOAD_DISK_MIN_FREE_BYTES`, retry window/delay config | Trace and implement actual enforcement; configuration alone must not be exposed as effective protection |
| R08 | Worker storage-domain/capability records exist without complete eligible-worker routing | `WorkerRegistration`, `register_worker`, dispatch code; acknowledged in upload guide | Multi-host support remains conditional on an accessible source and correct routing |
| R09 | Worker heartbeat is refreshed on registration/use and during active transfer; no independent periodic idle-heartbeat service found | `current_worker_registration`, `start_attempt_heartbeat`, stale-worker task | A future worker health panel needs idle-safe liveness and timestamps; do not label idle workers dead automatically |
| R10 | Current capacity deferral helper requires queued phase, but transport-specific reservation follows a claim changing the job to transferring | `claim_attempt`, `defer_attempt_for_capacity`, bot/session tasks | Reproduce capacity contention before adding safe-retry/drain claims to controls |
| R11 | Browser receipt partials remain local even when final job staging uses S3 | `create_resumable_upload`, `complete_resumable_upload` | Shared mount/affinity or a receipt storage redesign is needed across web hosts |
| R12 | Active-file list endpoints are unpaginated and mostly component-local fetches | `list_files_api`, `uploaded_files_page_json`, frontend pages | Server pagination/filtering/search and cache semantics precede large-library UX |
| R13 | Session owner is upload-process-local; downloads/recovery/provisioning use one-off locked clients | `telegram_utils.py` owner and `get_user_client` callers | Model lock contention and dependency failure truthfully; unified gateway is future architecture |
| R14 | Alert delivery scans unresolved records and does not gate repeated delivery on delivered_at | `core/tasks.py::deliver_pending_operational_alerts`, `core/alerts.py` | Define notification cooldown/repeat/escalation and independent delivery channels |
| R15 | Transport URL construction can include bot tokens in underlying HTTP URLs | `telegram_bot_api_url`, requests instrumentation to be added | Future telemetry must scrub full URLs/headers/errors before export; use route labels and aliases |
| R16 | CORS settings exist without corresponding installed middleware | `TeleStore/settings.py::MIDDLEWARE`, requirements | Preserve same origin or explicitly implement and verify cross-origin auth/CSRF/CORS |
| R17 | Docker CMD and Procfile differ in migrations/static startup and worker processes | `Dockerfile`, `Procfile` | One documented deployment process graph, release migrations and independent readiness checks |
| R18 | Initial app catches session/bootstrap failures as no user and waits before public rendering | `frontend/src/App.tsx` | Distinguish unavailable/offline/unauthenticated and keep public information accessible |

The runtime list is not exhaustive. Each entry needs a focused behavioral check before implementation tickets call it a proven bug. No fixes were applied in this discovery phase.

## 4. Full control-centre requirement: current versus needed

| Capability | Current source foundation | Still needed before a complete console is truthful |
|---|---|---|
| Transfer timeline | UploadJob/Attempt/Event, phase/version/status | Safe list/detail/event APIs, durable owner discovery, age/reason/next action projection |
| Queue and dispatch | DispatchOutbox and Celery tasks | Queue oldest-age/backlog metrics, broker/beat liveness, publication diagnosis |
| Workers/resources | Registrations, slots/leases | Independent liveness, effective capacity, draining semantics and operator authorization |
| Bot/channel/session status | BotChannelHealth, lock/owner code | Bounded probes, freshness/unknown distinctions, aliases and restricted detail |
| Requests and downloads | Django responses and stream bridge | Request/error/TTFB/stream-completion/egress metrics, client-disconnect classification |
| Distributed tracing | No configured telemetry stack in current dependencies | Trace propagation browser→Django→outbox/Celery→provider; sampling/redaction/export/query |
| Browser health | No real-user telemetry pipeline | Errors, navigation failures and field performance with privacy controls |
| Backup/recovery | Run/replica/event state, commands | Safe summaries, run details, verified coverage, drill history, RPO/RTO evidence |
| Infrastructure | Existing process settings only | CPU/memory/disk/scratch/database/Redis/gateway sensors and budgeted retention |
| Availability | Application-level alert records | Independent external probes and outage channel independent of Telegram |
| Incidents and audit | Domain events/alerts | Acknowledge/resolve/escalate, actor/reason/result audit and documented runbooks |
| Operational controls | Some protected backup/retry/recovery actions | Fine-grained permissions; dry-run impact; version checks; idempotency; controlled execution/results |
| Feature management | Startup environment flags | Read effective config first; any live override needs persistent policy, precedence and audit |

“Full application observability” must include inability to observe. Each future panel needs source, measurement interval, last updated, freshness threshold and an unavailable state. No data is different from zero failures. Monitoring and control are separate privileges.

## 5. Unresolved product decisions

These are documented unknowns, not a questionnaire or a requirement for the owner to do more work now. A future plan may propose explicit assumptions.

- Validated primary audience and its expected file counts/sizes/network conditions.
- Hosted service versus self-hosting emphasis, commercial terms and support commitments.
- Actual deployment host/provider/region and budget; source defaults are not confirmation.
- Availability target, allowed queue delay, recovery point/objectives and response ownership.
- Operator permission boundaries, review responsibilities and audit retention.
- Whether public docs, password reset, MFA, scoped/expiring keys or organizations enter scope.
- Expected retained-copy policy and whether policy changes apply only to future files or have reviewed historical impact.
- Supported browser/device matrix and localization priorities.

## 6. Research and historical evidence

The owner confirmed TypeSafe's official URL; a browser screenshot was inspected, but no assets or copy were adopted. Both UI/UX Pro Max entry points were read; the `.agents` copy lacks its advertised search script, so the `.codex` copy supplied the database search. Impeccable context ran once. HyperFrames website-to-hyperframes was read for the requested later campaign work. No HyperFrames video has been built or validated.

The early campaign illustration was generated before the owner clarified the discovery-first sequence. It is exploratory only and has not entered the application or design authority. Future work should re-evaluate it against the product record, not treat it as approved.
