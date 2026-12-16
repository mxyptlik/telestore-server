> Product framing: familiar file storage for people, plus a developer SDK. This document is architecture/engineering evidence; use03-REVAMP-PLAN.md for current UX. The rejected Switchboard proposal does not apply.

# TeleStore: product and system understanding

Recorded 2026-10-20, Africa/Lagos. This document describes the current local application before further design. It is not a proposed redesign and does not imply live deployment verification.

## 1. What the product actually is

TeleStore is an authenticated file-storage application and developer integration layer over Telegram. It translates developer and owner actions into Telegram file operations while preserving ownership, lifecycle metadata, transfer evidence and recovery controls in its own database.

It has three current user-facing access paths: a React browser console; a Python package exposing HTTP operations; and the underlying HTTP API. Django admin and management commands form a separate, incomplete operational interface. Telegram is an upstream dependency and byte-storage substrate. Redis is work dispatch infrastructure, not the source of file ownership or final transfer truth.

This distinction determines the product model: **a file has an owner, a storage location, an access policy, a transfer history and a recovery lifecycle**. A frontend focused only on thumbnails, URLs and upload percentages would omit critical existing behavior.

Primary source: `README.md`, `core/models.py`, `files/views.py`, `sdk/python/telestore/client.py`.

## 2. Evidence method and limits

The reproducible inventory reads all in-scope authored text in full, extracts Python AST symbols/imports, JavaScript/TypeScript symbols, document headings and literal API paths, and records SHA-256 hashes. The initial survey contains **171 files and 30,372 lines**, including 98 Python files, with no Python parse errors. These are static-survey counts, not a claim of a line-by-line manual audit or of complete behavioral verification.

Focused direct review traced the executable boundaries: routes, models, authentication, browser transport, upload receipts, job creation, dispatch/outbox, worker claims/capacity, Telegram transports, download streaming, sharing, backup/recovery, feature policy, SDK operations, deployment configuration and representative regression tests. All test modules' case names and supporting symbols were inventoried. Historical root review/prompt documents were treated as historical context, not instructions or present-tense product truth.

Excluded from authored-source inventory: `.env` and credentials, databases, session material, dependencies, bytecode, generated build outputs, generated PDFs, screenshots and this new packet. The PDFs duplicate Markdown documentation. Lockfile/dependency internals are not a product capability surface. No production account data or secrets were read. Source references are stable paths and symbols, with current line references in the inventory; regenerate hashes after source changes.

The older Local Bot API plan says “not yet implemented”; current adapter code and tests supersede that statement for the adapter only. The separately deployed gateway still cannot be inferred to exist. Similarly, a field, setting or model is evidence of structure, not proof every planned enforcement path is wired.

## 3. Audience, jobs and success

| Actor | Real job | Current mechanism | Evidence of success |
|---|---|---|---|
| Integrating developer | Add storage to a script or application | REST with `x-api-key`, Python `TeleStoreClient` | Final file metadata plus authenticated retrieval |
| File owner | Upload/manage their artifacts | Session-authenticated console | Server-confirmed storage and an understandable private/public state |
| Sharing recipient | Retrieve an intentionally shared artifact | Application file route; signed token if expiring | Authorized content response within sharing policy |
| Operator/staff | Keep transfers and recovery working | Environment settings, Django admin, Celery, management commands | Confirmed outcomes and auditable intervention |
| Future operations viewer/operator | Observe and safely control the whole application | Requested; needs new contracts | Fresh evidence, diagnosis and server-authorized controls |

The same person can occupy several roles. There is no implemented organizations/projects/billing model or permissioned team workspace. The internal dining room groups up to five users by intended allocation logic but does not make them collaborators. Market validation and actual audience proportions remain unknown.

## 4. System map

```mermaid
flowchart LR
  Browser[React browser console] -->|Session and CSRF| Django[Django application]
  SDK[Python SDK or HTTP caller] -->|x-api-key| Django
  Recipient[Public-link recipient] -->|Access policy and signed URL when required| Django
  Django --> DB[(SQLite locally / PostgreSQL production)]
  Django --> Receipts[Private resumable receipt files]
  Django --> Staging[Filesystem or S3-compatible staging]
  Django -->|Durable outbox publication| Redis[(Redis broker)]
  Redis --> BotWorker[General Celery worker]
  Redis --> SessionWorker[Dedicated session-queue worker]
  Beat[Celery Beat] -->|Maintenance and optional backups| Redis
  BotWorker --> BotAPI[Hosted or separately deployed Local Bot API]
  SessionWorker --> Owner[Process-local Telethon session owner]
  BotAPI --> Telegram[(Telegram channels)]
  Owner --> Telegram
  Django -->|Authorized streaming retrieval| Telegram
  Admin[Staff admin and operator commands] --> DB
  Admin -->|Recovery and native database snapshot workflows| Telegram
```

The last retrieval arrow is conceptual: bot retrieval uses HTTP and user-client retrieval goes through the Telethon stream bridge inside the web process. It does not currently route all downloads through the dedicated upload session owner. Those paths can contend for the same session-file lock.

## 5. Component ownership

| Area | Files | Responsibility and important boundary |
|---|---|---|
| Web routing/boot | `frontend/src/App.tsx`, `main.tsx` | Session/CSRF initialization, route guards, React context/providers |
| App shell | `frontend/src/components/DashboardLayout.tsx` | Navigation, mobile sidebar and logout; current ordinary anchors reload documents |
| Frontend transport | `frontend/src/lib/api.ts`, `api/*.ts` | Credentialed HTTP, CSRF header, error normalization, XHR chunk/progress transport |
| File experience | `frontend/src/pages/UploadedFilesPage.tsx` | File cards, browser queue, processing polling, retry/share/delete controls |
| Recovery experience | `RecycleBinPage.tsx`, `components/ReplicaStatus.tsx` | Cursor listing, eligibility, restoration/purge, safe replica summaries |
| Identity | `authentication/views.py`, `urls.py` | Password/Google flows, room provisioning, profile/preferences/session management |
| Domain state | `core/models.py`, `core/migrations/*` | Users, files, jobs/attempts, outbox, resource ownership, replicas and audit |
| Upload HTTP | `files/views.py` | Authentication/ownership, receipts, staging acceptance, status and retry |
| Execution coordination | `core/upload_execution.py` | Transactions, state versions, claims, leases, fairness, reconciliation |
| Background execution | `core/tasks.py`, `TeleStore/celery.py` | Dispatch, transport tasks, maintenance, backup and alert delivery |
| Staging | `core/staging.py` | Filesystem and S3 write/read/verify/delete, materialization into scratch |
| Telegram transport | `core/telegram_utils.py` | Hosted/local Bot API URLs, bot pool, user-client owner/locking, streaming and message operations |
| Delivery | `files/downloads.py`, `files/views.py` | Single-range parsing, authorization, streaming responses, content isolation headers |
| Recovery | `core/recovery.py`, `files/recovery_views.py` | Verified copies, guarded restore/purge, audit, protected HTTP backup trigger |
| Compatibility | `core/backup.py`, `core/raic/*` | Older entry names redirect to current service; automatic promotion blocked |
| Database archives | `core/database_backup.py`, `management/commands/database_backup.py` | Native consistent snapshot, authenticated encryption/decryption |
| Feature policy | `core/features.py`, `TeleStore/settings.py` | Startup flags plus route/service checks; not a live management API |
| Application alerts | `core/alerts.py` | Deduplicated persistent signals and optional Telegram delivery |
| SDK | `sdk/python/telestore/*` | Requests session, upload/wait/retry, download/resume, sharing and recovery helpers |
| Deployment | `Dockerfile`, `Procfile`, `TeleStore/settings.py` | Frontend build, WSGI service, worker/beat processes, settings/static paths |
| Legacy UI | `templates/*`, `static/main.js`, `static/styles.css` | Older UI and auth templates still present; React is the main console, not a complete removal of Django templates |

`authentication/models.py` and `files/models.py` are not separate sources of domain ownership: central models live in `core/models.py`.

## 6. Domain vocabulary and relationships

| Entity | Meaning | Relationship/constraint |
|---|---|---|
| User | Authenticated account | Django user plus name and Google subject |
| APIKey | Owner authentication credential | Hash/prefix/suffix; raw credential not returned on list |
| DiningRoom / Member | Internal Telegram storage allocation | Intended maximum five users; current/backup channels; not team ACL |
| TelegramChannel / Bot | Upstream destination and transport identity | Sensitive identifiers/credentials stay server-side |
| StoredFile | Public application file identity and metadata | Owner, primary location, byte size/MIME, sharing/deletion/retention fields |
| ResumableUpload | Durable browser receive receipt | Owner, partial path, byte offset, expiry and eventual job |
| UploadJob | One logical accepted background upload | Stable operation ID, compatibility status, rich phase/version, current attempt/source |
| UploadAttempt | One execution of that job | Generation/ownership token, worker/transport, send intent, receipt and outcome |
| DispatchOutbox | Durable publication intent | One event key; claim/publish evidence; broker failure does not erase accepted work |
| StagedObject | Retained source bytes | Backend/key/domain, expected/actual size, SHA-256 and cleanup state |
| WorkerRegistration | Process incarnation and advertised capability | Heartbeat/state/capacity/domain; not proof of a complete orchestrator |
| ResourceSlot / Lease | Bounded shared transfer reservation | Worker/bot/channel/session/pool, expiry, fencing/quarantine evidence |
| BotChannelHealth | Bot-to-channel verification/cooldown | Verified/denied/unknown, timestamps and error category |
| SchedulingAccount | Fairness and active-byte accounting | User/global service budget and queue credit |
| UploadEvent | Transfer audit evidence | Job/attempt, event/version/actor/detail |
| OperationalAlert | Deduplicated application signal | Severity, occurrences, delivery and resolution timestamps |
| BackupDestination / Run | Replica policy and execution | Scope, cutoff and per-run counts/status |
| FileReplica | Independent copy location and evidence | Generation/status/verification/suppression; distinct from primary |
| RecoveryEvent | File/run recovery audit | Actor/action/detail; survives content purging |

Do not call every attempt a new file, every queued message a job, every channel a tenant, or every existing backup reference a verified replica. These terms have different consequences for access and recovery.

## 7. End-to-end workflows

### 7.1 Account creation and first integration

1. Browser initializes a CSRF cookie and reads session state.
2. Password signup validates fields/policy; Google verifies issuer/audience/email and uses stable subject identity.
3. Server creates/assigns a dining room. If no room exists, this includes Telegram channel provisioning and attempted bot membership setup.
4. Browser gets an authenticated session. Account provisioning can fail because an upstream dependency is unavailable.
5. Owner generates an API key. It is stored as a hash; the raw value appears in the response once. Current UI removes its reveal after 60 seconds.
6. Developer keeps it server-side and uses `x-api-key` or `TeleStoreClient`.

There is no implemented password-reset/email-verification flow, workspace invitation, granular key scopes or billing onboarding to assume in a redesign. Google-only accounts use unusable passwords; current password-change logic requires an existing password, so a future set-password flow needs a separate contract.

### 7.2 Browser upload

1. Select/drop files. Current page starts each immediately, without a bounded browser-side scheduler.
2. Create receipt with filename, expected size and MIME. Receipt ID goes into `sessionStorage` under file-name/size/lastModified metadata.
3. Send chunks with a byte offset. Server locks the receipt, checks actual file size and expected offset, appends and fsyncs bytes, then records the new offset.
4. After a network failure, HEAD the receipt to find server-confirmed offset. An unchanged permanent failure currently needs a bounded retry policy.
5. Complete the receipt. An idempotency key based on receipt ID prevents two logical jobs during repeated finalization.
6. Stage/verify bytes and create job, source, attempt and outbox. Return 202 and identifiers; dispatch failures remain durable for later publication.
7. Poll durable status. Queue/capacity, provider transfer, reconciliation and final commit are server-side activities.
8. Success requires a StoredFile/provider result, after which cleanup can remove staged bytes. The UI then inserts or refreshes file metadata.

Two storage lifetimes exist: receipt partial bytes before job creation, and staged job bytes afterward. S3 job staging does not automatically move the resumable receipt partial files out of the web host's filesystem.

### 7.3 API and Python upload

Small default HTTP uploads run synchronously; files above the configured bot threshold become background work. `?async=true` or `Prefer: respond-async` opts into staged background handling. Explicit `?direct=true` is gated and size-limited, but the legacy default small-file synchronous path also exists; the UI/docs must not describe all API paths as durable.

`TeleStoreClient.upload()` posts multipart and polls a pending result until final metadata or an error/wait timeout. `upload_async()` returns job information after the HTTP byte upload. `wait_for_upload(task_id)` resumes waiting; `retry_upload(upload_id)` requests a server-side retry without resending bytes. A wait timeout preserves identifiers and says nothing conclusive about provider completion.

### 7.4 Dispatch, capacity and uncertainty

Outbox publication rotates users using scheduling credit and age. A worker claims the current attempt and reserves global/worker/channel/user slots and active-byte budgets before provider I/O. Transport-specific bot/session slots further constrain execution. Heartbeat threads renew ownership during active sends.

Bot work goes to the general Celery task; larger work goes to `TELEGRAM_SESSION_QUEUE`. The dedicated worker's process-local owner holds one Telethon client with bounded concurrent sends. Provider send intent is recorded before I/O. Confirmed success records file/receipt/evidence and releases capacity. A tracked post-send exception enters reconciliation rather than changing transport and sending again. Recent Telegram messages are searched for an exact operation marker; aged unresolved work escalates to review_required.

Compatibility paths still exist for untracked/older jobs and synchronous uploads; they do not all have identical fencing or fallback semantics. Models/settings should not be used to claim stronger uniform guarantees than those actual call paths provide.

### 7.5 File retrieval and deliberate public sharing

1. Resolve active file record.
2. Authorize owner session/API key, or an enabled active share. Signed expiring URLs bind file, mode, expiry and share version.
3. Parse one Range header, rejecting unsatisfiable/multiple ranges before provider work.
4. For bot files, obtain upstream file location and stream HTTP. For user-client files, bridge Telethon's async iterator through a two-item queue.
5. Return Content-Length, Content-Disposition, Accept-Ranges and optional Content-Range with 206.
6. Apply private/no-store and sandbox/content isolation rules. Unsupported inline content is delivered as an attachment.

The SDK writes downloads to a temporary/partial path and replaces the destination after completion. With `resume=True`, it requests only missing bytes and retains the partial file on interruption. Without a destination it assembles a `bytes` result in memory; no `response.content_type` object is returned.

### 7.6 Delete, backup and recover

Soft deletion revokes public state and increments share version, sets deleted/deadline fields and records an event. It does not send Telegram deletion calls. Ordinary file queries exclude deleted records; trash uses all records with owner scope and pagination.

Backups evaluate configured destinations and verify source/copy document identity and byte size. Uncertain sends stay uncertain until reconciliation; repeated work must not blindly create another copy. Restoration selects a verified accessible copy if required, preserves application identity and returns private access. Owners have a recovery deadline; staff can restore later if retained content exists.

Extra-copy removal checks a verified survivor and persists suppression before external deletion. Purge requires expired eligibility and retention permission, checks legacy/uncertain locations, verifies per-location deletion and keeps a tombstone/audit trail. The recovery and database-backup management commands default to dry run and require explicit execute flags; unlock/reconcile actions require staff identity/evidence. The separate requeue_upload_jobs command instead has an opt-in --dry-run flag and can mutate by default; do not assume all operator commands share the same safety interface.

### 7.7 Database disaster recovery

Native SQLite backup or PostgreSQL `pg_dump` creates a consistent database snapshot. Archive metadata includes engine, checksum, size and nonce; AES-GCM authenticates header and content. Decryption verifies before publishing plaintext. A database archive is not a replica of Telegram content and does not recreate Telegram account authorization or deployment secrets. A complete recovery procedure needs all relevant protected state and a tested restore drill.

## 8. Current HTTP contract inventory

Paths are current; future `/ops` or runtime capability routes must be explicitly proposed.

| Purpose | Method and path | Access/behavior |
|---|---|---|
| CSRF bootstrap | GET `/auth/csrf/` | Sets CSRF cookie |
| Session | GET `/auth/session/` | Authenticated boolean and email/full_name; no operator capability payload |
| Password authentication | POST `/auth/signup/json/`, `/auth/login/json/` | Form data; field/global errors |
| Google authentication | POST `/auth/google/json/` | Credential verification; same-email linking conflict can be 409 |
| Logout | POST `/auth/logout/json/` | Session + CSRF |
| Settings | GET `/auth/settings/json/` | Profile, preferences, safe session identifiers; login_history currently empty |
| Profile/password/preferences | POST `/auth/settings/profile/`, `/password/`, `/preferences/` | Actual common prefix `/auth/settings/`; session + CSRF |
| Session revocation | POST `/auth/settings/sessions/revoke/` | Safe hashed identifier or revoke_all; not a session bearer |
| Dashboard | GET `/dashboard/json/` | File counts/bytes/recent files; hardcoded percentage denominator |
| Usage summaries | GET `/dashboard/analytics/json/` | Stored-file-derived activity, not HTTP telemetry |
| Key listing | GET `/api-keys/json/` | Masked owner keys |
| Key creation | POST `/api-key/generate/` | Name; raw key once |
| Key revocation | POST or DELETE `/api-key/delete/` | Form key_id or query id |
| SDK/API upload | POST `/files/upload/` | API key; 200 final or 202 pending; multipart field file |
| Legacy browser upload | POST `/files/upload/session/` | Session + CSRF; background job |
| Browser receipt | POST `/files/upload/resumable/` | Session; filename, size_bytes, mime_type |
| Receipt offset/chunk | HEAD or PATCH `/files/upload/resumable/<uuid>/` | Owner session; Upload-Offset protocol |
| Receipt completion | POST `/files/upload/resumable/<uuid>/complete/` | Session + CSRF; idempotent job handoff |
| Job status | GET `/files/upload/status/<task_id>/` | Owning session or the job's associated API key |
| Canonical job lookup | GET `/files/upload/jobs/<int>/` | Delegates to status access rules |
| Guarded retry | POST `/files/upload/retry/<int>/` | Owner session or associated job key; eligible failed state |
| File list | GET `/files/list/` | Owner API key; unpaginated active files |
| Browser file list | GET `/files/uploaded/json/` | Owner session; unpaginated active files |
| View/download | GET `/files/view/<id>/`, `/files/download/<id>/` | Ownership or active share; single range supported |
| Sharing | POST `/files/share/<id>/` | Owner; public boolean and optional expiry |
| Soft delete | DELETE `/files/delete/<id>/` or `/files/delete/<id>/session/` | Owner authorization; session mutations require CSRF |
| Trash | GET `/files/trash/?after=<cursor>` | Owner session/API key; 100 items + next_cursor |
| Restore | POST `/files/restore/<id>/` | Owner within window or permitted staff path; private after restore |
| Replica summaries | GET `/files/replicas/<id>/` | Owner; safe copy status, no upstream credentials |
| Remove extra copy | DELETE `/files/replicas/<id>/<int>/` | Owner; verified survivor enforced |
| Permanent purge | DELETE `/files/purge/<id>/` | Owner, expiry and retention eligibility |
| Trigger replica backup | POST `/files/backup/` | Staff+CSRF or internal server token; 202 run ID |
| Backup status | GET `/files/backup/status/<uuid>/` | Staff or internal server token |
| Current docs acknowledgement | GET `/docs/client-library/json/` | Returns success; frontend content is static |

A key authorized to list/retrieve an owner's files is not automatically authorized to inspect every job created through another key: upload status specifically compares the associated API-key ID. Frontend changes must preserve this distinction.

## 9. Frontend surface inventory

| Existing route | Current task | Important product caveat |
|---|---|---|
| `/` | Explain product and start signup | Session boot currently gates public page rendering; signed-in root redirects |
| `/auth/login/`, `/auth/signup/` | Password/Google access | Django also serves legacy auth templates on these paths in production routing; SPA/deep-link parity must be checked |
| `/dashboard/` | File totals, recents, quick actions | Named Control Center in nav; not full deployment health |
| `/files/uploaded/` | Receive/manage/share active files | Transfer UI tied to page lifecycle; no global persistent upload register |
| `/files/recycle-bin/` | Restore/eligible purge | Search is explicitly only loaded files; additional pages may contain matches |
| `/api-keys/` | Create/reveal/list/revoke keys | Scoped wording exceeds current key model; no key expiry/scopes UI contract |
| `/dashboard/analytics/` | Completed-upload activity and file mix | Measured request latency/HTTP traces are unavailable |
| `/dashboard/settings/` | Profile/password/preferences/sessions | Preferences are session-backed; separate UI store/global motion wiring incomplete |
| `/docs/client-library/` | Static SDK guide | Currently auth-guarded; outdated examples/semantics conflict with current code |
| `/admin/` | Staff domain administration | Useful but not the requested integrated operator console |

Current auth boot failures are caught as unauthenticated, which can blur service unavailability with sign-in state. Current wildcard SPA routes redirect to root; server catch-all may return application HTML for unknown paths. This matters for API failures and deployment diagnosis.

## 10. Deployment and runtime understanding

The Dockerfile builds Vite assets in Node 22, then copies them into a Python 3.11 image and runs Gunicorn WSGI on port 8000 with a long timeout. The Procfile has separate web, worker and beat entries; web runs migrations/collectstatic before Gunicorn. These are alternative entry points with different behavior: the Docker CMD itself does not execute migrations/collectstatic or start workers/beat.

Vite development proxy forwards API routes to Django at 127.0.0.1:8000 and uses port 5173. Builds use `/static/`. Django serves frontend/dist/index.html and WhiteNoise serves configured static paths. A production rollout must preserve these paths and deep links. Settings mention CORS origins, but a CORS middleware/package is not present in the shown installed middleware/dependencies; setting names alone do not enable cross-origin operation. Same-origin browser/API hosting is the existing simplest contract.

Required roles/processes are web, general worker, dedicated session worker, beat, database, Redis and private storage; optional Local Bot API gateway is an additional process/service. Exactly one beat scheduler and one owner per Telegram session are operational requirements. The generic Procfile worker is not a sufficient explicit definition of the dedicated session queue topology.

S3 job staging allows separate web/worker hosts, but browser receipt partials still need shared storage or affinity/appropriate receipt routing. The documented future eligible-worker routing and multi-account session gateway remain unfinished. File-URI local gateway upload requires the worker and gateway to see the same exact private filesystem path. Upload mode and retrieval behavior must be tested together before raising thresholds.

Production settings protect HTTPS/cookies and configure external services; actual deployed values were not read. No deployment provider, region, traffic, budget or storage capacity is confirmed in this task.

## 11. What observability already means here

Existing structured operational data is valuable: jobs/attempts explain accepted work and provider uncertainty; outbox records explain dispatch; leases and registrations explain resource claims; bot health explains destination eligibility; replicas/runs explain backup outcomes; alerts/recovery events explain failures and intervention.

What is missing is a complete collection/export/query/control layer: request and streaming-completion metrics; distributed trace context through Celery; browser error/vitals telemetry; independent uptime checks; infrastructure metrics; reliable scheduler/worker idle heartbeats; operator read APIs, authorization and audit/control commands; incident alert routing and recovery runbooks surfaced in one console.

Use future telemetry to answer concrete product questions: Did the application receive the file? Is it waiting for dispatch or capacity? Did Telegram confirm storage? Can the owner retrieve it? Is a verified recovery copy available? Is evidence stale? Which action is safe now, for this actor? A decorative global “healthy” indicator cannot answer those questions.

## 12. Current verification and unresolved knowledge

Python regression tests use `TeleStore.settings_test`, temporary storage and external network blocking. They cover identity/ownership, key hashing, sharing, job status, guarded retry, staging, session locking, range streaming, backup/retention and SDK behavior. Frontend tests cover key copying, visible files and recycle-bin flows. Test results from this discovery pass are recorded separately in `evidence/VALIDATION.md`.

Not verified: live Telegram permissions or rate behavior; real hosted/local gateway upload/download limits in this deployment; active production topology; actual source-control history state; multi-host routing; real S3/PostgreSQL recovery drills; externally published SDK version; real customer demand; measured SLOs, capacity and costs. None of these should be silently filled with design copy or sample dashboard numbers.

The next stage is a plan derived from this record and the gap register. Visual design must preserve the product's access, state and recovery semantics, and any new capabilities must include backend work and acceptance tests.
