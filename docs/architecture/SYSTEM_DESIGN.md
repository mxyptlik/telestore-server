# TeleStore System Design

Status: sections 1-23 document the implementation baseline at commit `4b56f11`, plus
the permanent-delete commit `1d5b19c` and recycle-bin commit `a27730c`. The upload
controls designed for items 2 and 4-7 are implemented through the current working
tree, including bounded parallel user-session sends. This document will receive the
resulting commit ID after verification.

Updated: 2026-09-14. Implementation baseline documented: 2026-09-13.

Design companions:
- [Detailed execution plan](../planning/UPLOAD_EXECUTION_PLAN_2_4_7.md): schemas, policies,
  settings, implementation sequence, migration and release tests.
- [Scheduling decision guide](SCHEDULING_AND_UPLOAD_DECISIONS.md): terminology,
  worked examples and reasoning behind the proposal.

The exported system-design PDF remains a dated snapshot and has not been regenerated.

## 1. Purpose and vocabulary

TeleStore exposes ordinary web and Python interfaces while using private Telegram
channels as the physical file store. It is best understood as a **control plane**:
the Django application controls identity, authorization, file metadata, sharing,
job state, backup policy, and audit history. Telegram is the **data plane** that
holds file bytes as messages.

Terms used throughout this document:

- **Primary**: the Telegram message currently used to read a file.
- **Replica**: another Telegram message containing the same Telegram document.
- **RAIC**: TeleStore's replica policy. It targets a configurable number of copies
  across configured Telegram channels. It is not RAID and provides no block-level
  parity or transactional guarantee across Telegram.
- **Generation**: the recorded lineage distance from primary to replica. It is not
  a historical content version.
- **Staging**: temporary disk storage between receiving an HTTP upload and sending
  it to Telegram. It is deleted after success and retained after failure for retry.
- **Upload job**: durable database state for an asynchronous upload.
- **Soft delete**: revoke access and hide a file without erasing its Telegram bytes.
- **Purge**: erase all known Telegram copies after policy checks. Audit metadata stays.
- **Signed link**: a URL containing a tamper-resistant, time-limited authorization token.
- **Bot transport**: Telegram's HTTPS Bot API, used for files up to 20 MiB here.
- **User transport**: Telethon/MTProto using a dedicated Telegram user session.

## 2. Scope and evidence

This document covers Django, React, the Python SDK, PostgreSQL/SQLite, Redis,
Celery, Telegram bots, the Telethon user session, uploads, downloads, sharing,
replication, recovery, database snapshots, feature flags, and deployment. Claims
about implemented behavior are grounded in source and tests. Live throughput,
uptime, 8,000 concurrent operations, multi-host safety, and successful production
restore are not claimed because they have not been demonstrated.

The key implementation modules are:

| Concern | Modules |
| --- | --- |
| Domain records | `core/models.py` |
| Upload orchestration | `files/views.py`, `core/tasks.py` |
| Telegram transport | `core/telegram_utils.py` |
| File delivery | `files/views.py`, `files/downloads.py` |
| RAIC and recovery | `core/recovery.py`, `files/recovery_views.py` |
| Database snapshots | `core/database_backup.py` |
| Authentication | `authentication/views.py` |
| Feature policy | `core/features.py` |
| Browser application | `frontend/src` |
| Python client | `sdk/python/telestore` |

## 3. System context

```mermaid
flowchart LR
  Owner[File owner] --> Web[React web application]
  Developer[SDK consumer] --> SDK[Python SDK]
  Anonymous[Anonymous link visitor] --> Django
  Operator[Staff / operator] --> Django[Django control plane]
  Web --> Django
  SDK --> Django
  Django --> DB[(PostgreSQL or SQLite)]
  Django --> Redis[(Redis)]
  Redis --> Worker[Celery worker]
  Django --> Stage[(Upload staging)]
  Worker --> Stage
  Django --> BotAPI[Telegram Bot API]
  Worker --> BotAPI
  Django --> Telethon[Dedicated Telethon session]
  Worker --> Telethon
  BotAPI --> Channels[(Private Telegram channels)]
  Telethon --> Channels
  Operator --> Snapshot[Encrypted DB snapshot command]
  Snapshot --> DB
  Snapshot --> Archive[(Local archive / optional private S3)]
```

Trust is concentrated in Django and workers: both can access metadata, Telegram
credentials, and staged bytes. The browser receives neither bot tokens nor Telegram
channel identifiers. Anonymous users receive only content authorized by an active
public policy or a valid signed link.

## 4. Logical architecture

```mermaid
flowchart TB
  subgraph Clients
    React[React SPA]
    Py[Python SDK]
    Ops[Management commands / Django admin]
  end
  subgraph WebProcess[Django web process]
    Auth[Authentication and API keys]
    Admission[Upload admission]
    Access[File access and sharing]
    RecoveryAPI[Recovery API]
    Policy[Feature policy]
  end
  subgraph DurableControl[Durable control state]
    SQL[(Relational database)]
    Stage[(Staged files)]
  end
  subgraph Async[Asynchronous processing]
    Broker[(Redis broker)]
    BotTask[Bot upload task]
    LargeTask[Large upload task]
    ReplicaTask[Replica backup task]
  end
  subgraph Telegram
    Pool[Bot pool]
    Session[Serialized user session]
    Primary[(Primary channels)]
    Backup[(Backup channels)]
  end
  React --> Auth
  Py --> Auth
  Auth --> Policy
  Auth --> Admission
  Auth --> Access
  Auth --> RecoveryAPI
  Admission --> SQL
  Admission --> Stage
  Admission --> Broker
  Broker --> BotTask
  Broker --> LargeTask
  Broker --> ReplicaTask
  BotTask --> Pool --> Primary
  LargeTask --> Session --> Primary
  ReplicaTask --> Session --> Backup
  Access --> Pool
  Access --> Session
  RecoveryAPI --> Session
  Ops --> RecoveryAPI
  Ops --> SQL
```

This is a modular monolith with background workers, not a microservice system.
That keeps authorization and transactional metadata local, but workers and web
processes still share database, broker, credentials, and staging assumptions.

## 5. Use cases

```mermaid
flowchart LR
  Owner((Owner)) --> U1[Upload]
  Owner --> U2[List and download]
  Owner --> U3[Make public / private]
  Owner --> U4[Soft delete]
  Owner --> U5[Restore in recovery window]
  Owner --> U6[Inspect/remove extra replicas]
  Owner --> U7[Purge after expiry if policy permits]
  SDKUser((SDK user)) --> U1
  SDKUser --> U2
  SDKUser --> U3
  SDKUser --> U4
  SDKUser --> U5
  Anonymous((Anonymous)) --> U8[Use an active public or signed link]
  Staff((Staff/operator)) --> U9[Trigger/inspect backup run]
  Staff --> U10[Restore after expiry]
  Staff --> U11[Reconcile/unlock/purge]
  Staff --> U12[Create/decrypt database snapshot]
```

Users do not directly browse backup channels. An operator controls destinations,
post-expiry recovery, reconciliation, and database archives.

## 6. Domain and data model

```mermaid
classDiagram
  class User { username; full_name; google_subject; is_active }
  class APIKey { key_hash; prefix; last_four; name; last_used }
  class DiningRoom { name; current_channel; backup_channel; last_backup_date }
  class DiningRoomMember { joined_at }
  class TelegramChannel { chat_id; invite_link; is_active; is_banned }
  class Bot { token; username; file_count; is_active }
  class StoredFile { file_id; message_id; filename; mime_type; size_bytes; is_public; public_expires_at; deleted_at; recoverable_until; purged_at; share_version; operation_token }
  class UploadJob { staged_path; task_id; status; error_message; created_at; updated_at }
  class BackupDestination { enabled }
  class BackupRun { id; cutoff; scope; status; succeeded; failed; skipped }
  class FileReplica { message_id; generation; status; verified_at; suppressed }
  class RecoveryEvent { action; actor_id_value; detail; created_at }
  User "1" --> "*" APIKey
  User "1" --> "*" StoredFile
  User "1" --> "*" UploadJob
  User "*" --> "*" DiningRoom : membership
  DiningRoom "1" --> "*" BackupDestination
  TelegramChannel "1" --> "*" StoredFile : primary
  TelegramChannel "1" --> "*" FileReplica
  Bot "0..1" --> "*" StoredFile
  APIKey "0..1" --> "*" StoredFile
  StoredFile "1" --> "*" FileReplica
  FileReplica "0..1" --> "*" FileReplica : source lineage
  BackupRun "0..1" --> "*" RecoveryEvent
  StoredFile "0..1" --> "*" RecoveryEvent
  UploadJob "0..1" --> "0..1" StoredFile : result
```

Important invariants:

1. `StoredFile.file_id` is globally unique and stable across restore.
2. Ordinary queries use an active-only manager; recovery uses `all_objects`.
3. API keys are stored as SHA-256 hashes; the raw key is returned only at creation.
4. One file has at most one replica row per destination channel.
5. A replica is not trusted merely because a row exists; verification checks the
   Telegram message size and document identity where identity is available.
6. User and primary channel deletion use `PROTECT` while retained files reference them.
7. Recovery operations use a per-file database token to prevent concurrent mutation.
8. An upload job becomes successful only after a `StoredFile` is associated.

Legacy fields (`backup_message_id`, `backup_file_id`, `backup_channel`,
`is_backed_up`) remain for migration compatibility. New work uses `FileReplica`.

## 7. Authentication and authorization

There are two application authentication modes:

- Browser requests use Django sessions and CSRF protection for mutations.
- SDK/API requests use `x-api-key`. The server hashes the supplied key and looks up
  only active owners. Existing plaintext legacy rows are converted when authenticated.

Password and Google login create or authenticate Django users. Google identity is
bound by provider subject, and a verified-email collision with an existing password
account is not silently linked. Session-management responses use HMAC-derived
identifiers rather than returning raw Django session keys.

Authorization is ownership-first: private file operations require the owning user
through either session or API key. Cross-owner lookup generally returns 404 to avoid
confirming that a file exists. Staff has additional recovery authority, while the
backup trigger also accepts an optional constant-time-compared internal token.

## 8. Upload architecture

This section describes current behavior. Durable staging, attempts, the transactional
outbox, reconciliation, capacity leases and bounded session-owner concurrency are
implemented. Section 24 records the target architecture and explicitly labels its
remaining deferred elements.

The server hard limit and SDK preflight limit are 2 GiB. The current routing limit
for bots is 20 MiB because a file must remain retrievable using the hosted Bot API.

### 8.1 Small synchronous API upload

```mermaid
sequenceDiagram
  actor Client
  participant D as Django
  participant T as Temporary file
  participant B as Bot pool
  participant U as User session
  participant G as Telegram channel
  participant DB as Database
  Client->>D: POST /files/upload/ + x-api-key
  D->>T: Write request chunks
  D->>B: Select available least-used bot
  B->>G: sendDocument
  alt bot succeeds
    G-->>D: file_id + message_id
  else bot attempts fail
    D->>U: Telethon fallback
    U->>G: send_file
    G-->>D: document/message identifiers
  end
  D->>DB: Create/validate StoredFile
  D-->>Client: 200 final metadata
  D->>T: Delete temporary file
```

This path minimizes queue latency but holds the HTTP request open during Telegram
transfer. It is used only for small API uploads when asynchronous behavior was not
requested. It still writes a temporary local file because Telegram libraries need
a file object/path and Django receives multipart chunks.

### 8.2 Dashboard and asynchronous upload

```mermaid
sequenceDiagram
  actor Client
  participant D as Django
  participant S as Staging
  participant DB as Database
  participant R as Redis
  participant W as Celery worker
  participant TG as Telegram
  Client->>D: Upload bytes
  D->>S: Persist chunks to unique path
  D->>DB: Create pending UploadJob
  D->>R: Publish task with chosen task identifier
  D-->>Client: 202 pending job identifiers
  loop status polling
    Client->>D: Request upload status
    D->>DB: Read authoritative job state
    D-->>Client: pending / processing / failed / success
  end
  R->>W: Deliver task
  W->>DB: Atomically claim pending job
  W->>TG: Bot upload or serialized user upload
  TG-->>W: identifiers
  W->>DB: Create StoredFile and mark success
  W->>S: Delete staged file
```

Dashboard uploads always use this job path. API callers opt in with `?async=true`
or `Prefer: respond-async`; large API uploads also return a job. The SDK's ordinary
`upload()` hides this distinction by polling, while `upload_async()` returns the job.

### 8.3 Upload state machine

```mermaid
stateDiagram-v2
  [*] --> pending: staged + job created
  pending --> processing: matching worker atomically claims
  pending --> failed: dispatch failure
  processing --> success: Telegram + StoredFile committed
  processing --> failed: transfer or metadata failure
  failed --> pending: explicit retry; staged bytes exist
  failed --> failed: retry blocked; staging missing
  success --> [*]: staging removed
```

Durable database state is authoritative. Celery result state is diagnostic only.
The status endpoint provides deterministic stuck reasons such as missing staging,
not dispatched, pending timeout, processing timeout, or unavailable broker result.
Only failed jobs may be retried, and the worker's task ID must match the recorded job.

### 8.4 Bot pool

Tokens come from the legacy single token and optional comma-separated token list,
then are synchronized into `Bot` rows. Selection excludes inactive/cooling bots and
orders by `file_count`. Membership checks are cached. Permission failure invalidates
membership, verifies once, cools down the bot, and allows bounded fallback attempts.
`sendDocument` preserves arbitrary files without Telegram media conversion.

Before a bot send, TeleStore creates a database-backed lease for one configured bot
slot and records bot/channel health. This prevents concurrent workers from claiming
the same configured slot. Redis remains a cache for membership checks; durable health
and capacity decisions require the shared database.

### 8.5 User session ownership

Files over 20 MiB and bot fallbacks use one Telethon session. One process owns the
Telethon session file and one authenticated client. Within that process, a semaphore
allows `TELEGRAM_SESSION_TRANSFER_CONCURRENCY` bounded parallel sends; default `2`.
The database also leases the same number of session slots across workers. Run only
one `telegram-session` worker process for one session file, using Celery's threads
pool. Multiple independent Telegram accounts/session aliases remain future work.

## 9. Download and view architecture

Private access is checked before fetching bytes. Inline viewing is denied for risky
HTML/SVG-like content; responses add no-sniff, no-store, and sandbox headers. Bot-
uploaded files that are safely retrievable may use the Bot API. Large or user-client
files use Telethon.

```mermaid
sequenceDiagram
  actor C as Browser / SDK
  participant D as Django
  participant DB as Database
  participant T as Telegram transport
  C->>D: GET view/download + auth, public policy, or token
  D->>DB: Active StoredFile + ownership/share checks
  alt invalid, expired, private, or deleted
    D-->>C: 404/403
  else authorized
    D->>D: Parse one HTTP Range
    D->>T: Stream requested byte interval
    T-->>D: bounded chunks
    D-->>C: 200 or 206 streaming response
  end
```

The SDK writes downloads to a temporary or `.part` file and atomically replaces the
destination only after expected length is received. `resume=True` uses an HTTP Range.
Calling SDK `download()` without a destination still joins all chunks in memory and
is therefore unsuitable for large files.

## 10. Sharing model

Files are private by default. Owners can enable:

- indefinite public access, which makes the stable direct URL a bearer-style link;
- timed access, which returns signed view/download URLs containing an expiry;
- private mode, which revokes anonymous access.

The signature binds file ID, mode, expiry, and `share_version`. Soft delete and
restore increment the version, invalidating previously issued signed links. Timed
links expire automatically. Indefinite links remain active until policy is revoked;
anyone possessing such a URL can use it while active.

## 11. RAIC replica backup

RAIC targets `BACKUP_REPLICA_TARGET` backup copies, excluding the primary.
Destinations are explicit `BackupDestination` rows associated with a user's dining
room. The application does not create Telegram channels automatically.

```mermaid
sequenceDiagram
  participant Beat as Celery Beat / operator
  participant Run as BackupRun
  participant R as Recovery module
  participant DB as Database
  participant TG as Telegram via Telethon
  Beat->>Run: Create run with cutoff/scope
  Run->>R: execute_run(run_id)
  loop active files in bounded batches
    R->>DB: Acquire per-file operation token
    R->>TG: Verify primary or surviving source
    loop configured distinct destinations
      R->>TG: Inspect known replica
      alt already verified
        R->>Run: skipped
      else confirmed missing
        R->>TG: Forward from verified source
        TG-->>R: destination message_id
        R->>DB: Persist identifier before verification
        R->>TG: Verify size + document identity
        R->>Run: succeeded or failed
      end
    end
    R->>DB: Release operation token
  end
  R->>Run: success / partial / failed
```

The job revisits old failures; it is not merely “everything after a timestamp.”
An unchanged verified copy is not recopied every run. A replica can itself become a
source if the primary is missing, which creates recorded generations. This supports
N copies and lineage, not N historical revisions of file content.

Ambiguous Telegram outcomes are marked `uncertain`; automatic resend is blocked to
avoid duplicates. Confirmed missing messages may be repaired. A deliberately removed
replica is marked suppressed before provider deletion so later backups do not silently
recreate it. Legacy backup locations must be reconciled before destructive purge.

## 12. Delete, restore, and purge

```mermaid
stateDiagram-v2
  [*] --> active
  active --> deleted_recoverable: owner soft delete
  deleted_recoverable --> active: owner or staff restore
  deleted_recoverable --> deleted_admin_only: deadline expires
  deleted_admin_only --> active: staff restore
  deleted_admin_only --> retained: retention=True
  deleted_admin_only --> purged: explicit purge and retention=False
  retained --> active: staff restore
  purged --> [*]: bytes gone; tombstone remains
```

Soft delete immediately hides the file, disables public sharing, clears expiry, and
increments share version. Default recovery is 60 days. Owners restore within that
window; only staff can restore afterwards. Restored files are private.

Permanent deletion is intentionally policy-bound. It is available only after the
deadline when `BACKUP_RETAIN_FINAL_COPY_AFTER_EXPIRY=False`. It deletes every tracked
replica and then the primary, confirming absence after each provider call. It retains
the `StoredFile` tombstone and `RecoveryEvent` history. Independent database snapshots
remain historical copies and are not modified.

## 13. Database backup

File replication cannot recover a lost metadata database, so TeleStore has a separate
native snapshot command:

1. SQLite uses the SQLite backup API and integrity check.
2. PostgreSQL invokes `pg_dump` in custom format with ownership/ACL excluded.
3. The plaintext native snapshot is encrypted with AES-256-GCM using a 32-byte key.
4. A header records engine, size, nonce, date, and plaintext SHA-256.
5. The encrypted archive is published without overwriting an existing output.
6. Optional S3-compatible upload uses the normal boto3 credential chain and verifies
   object length and checksum metadata.

Decryption writes only to a new drill file and authenticates the entire archive before
publication. This is not an in-place production restore command. Plaintext temporarily
exists on the operator disk; disk encryption and restrictive permissions still matter.

## 14. Feature policy

Deployment-wide feature switches are read at process startup and enforced centrally
for HTTP routes or at background entry points. They can disable registration, login,
key creation, uploads, retry, listing, delivery, deletion, restore, replica deletion,
database backup creation, sharing, analytics, profile/preferences, backup trigger/jobs,
and channel monitoring.

Authorization, ownership, CSRF, password/key hashing, and signature checks are not
feature-switchable. Per-user, company, or region policy is a documented future seam;
the current resolver accepts context but ignores it.

## 15. Security architecture and threat model

| Threat | Current control | Residual risk |
| --- | --- | --- |
| Database leaks API keys | Only SHA-256 hashes and masked metadata stored | Keys are bearer credentials; weak operational handling still leaks them |
| Cross-user object access | Owner-filtered queries; 404 on mismatch | Staff/operator compromise has wider reach |
| CSRF on browser mutations | Explicit CSRF validation | Internal-token path must never be exposed to browser code |
| Stolen public URL | Private default; expiry/signature; revocation version | Indefinite public URLs remain bearer-style |
| Malicious inline content | Attachment forcing; CSP sandbox; nosniff/no-store | Browser behavior and new MIME types need continued testing |
| Duplicate async execution | Atomic job claim and task-ID match | Telegram success followed by DB loss can require reconciliation |
| Loss during retry | Failed staging retained | Local disk loss removes retry bytes |
| Concurrent recovery mutation | Per-file operation token | Crash leaves lock requiring operator unlock |
| Replica corruption/substitution | Size and Telegram document identity verification | No independent content SHA-256 for Telegram replicas |
| Accidental last-copy deletion | Survivor verification; retention/purge policy | Operator can still configure dangerous policy |
| Secret leakage in Git | `.env`, sessions, DB, staging ignored; examples use placeholders | Existing historical leaks require rotation/history cleanup |
| Database archive disclosure | AES-256-GCM encryption | Key loss prevents recovery; snapshots contain sensitive rows |

Secrets include Django key, database URL, Telegram API ID/hash/phone, bot tokens,
Telethon session files, Redis credentials, backup internal token, database encryption
key, and optional S3 credentials. They must be rotated independently and supplied by
a secret manager in production.

## 16. Reliability, consistency, and failure semantics

There is no distributed transaction spanning HTTP upload, local disk, Redis, SQL,
and Telegram. The design therefore uses explicit states, durable identifiers,
idempotency checks, verification, and reconciliation.

- SQL commits do not make Telegram calls atomic.
- A Telegram timeout may mean “failed” or “completed but response lost.” Such outcomes
  must not be blindly repeated.
- Upload success requires Telegram identifiers and a committed `StoredFile`.
- Backup success requires a persisted message ID and subsequent verification.
- Purge success requires confirmed absence of every known copy.
- Status endpoints prefer durable SQL state so Redis outages do not turn normal polling
  into HTTP 500 responses.

Current observability is structured mainly through Django/Celery logs, `UploadJob`,
`BackupRun`, and `RecoveryEvent`. There is no metrics backend, trace propagation,
alerting policy, service-level objective, or operator dashboard for backup health.

## 17. Deployment architecture

### 17.1 Single-machine development or small deployment

```mermaid
flowchart TB
  subgraph Host[One machine]
    Proxy[Optional HTTPS reverse proxy]
    Web[Django / Gunicorn]
    Worker[Celery worker]
    Beat[Celery Beat]
    Redis[(Redis)]
    DB[(SQLite or PostgreSQL)]
    Stage[(Local staging directory)]
    Session[(Telethon session + lock)]
  end
  Proxy --> Web
  Web --> DB
  Web --> Redis
  Web --> Stage
  Redis --> Worker
  Worker --> Stage
  Worker --> DB
  Worker --> Session
  Beat --> Redis
  Web --> Telegram[(Telegram)]
  Worker --> Telegram
```

This matches current assumptions. SQLite is suitable for development and modest
single-host use, not high write concurrency. Web and worker must run under the same
OS identity or compatible permissions and share staging/session paths. Only one Beat
scheduler should publish periodic runs.

### 17.2 Multiple containers on one machine

Run separate web, worker, Beat, PostgreSQL, and Redis containers. Mount the same
durable volume into web and workers at the exact staging path. Mount the Telethon
session and lock where the user-client worker can access it. Prefer one designated
user-session worker queue. A local volume is sufficient because containers share a
host; it is not resilient to loss of that host.

### 17.3 Multiple machines or cloud instances

```mermaid
flowchart TB
  LB[HTTPS load balancer] --> W1[Django instance]
  LB --> W2[Django instance]
  W1 --> PG[(Managed PostgreSQL)]
  W2 --> PG
  W1 --> R[(Managed Redis)]
  W2 --> R
  W1 --> Object[(S3-compatible staging)]
  W2 --> Object
  R --> BW[Bot worker pool]
  R --> UW[Dedicated user-session queue worker]
  BW --> Object
  UW --> Object
  BW --> TG[(Telegram)]
  UW --> TG
  PG --> DBS[(Encrypted independent DB archives)]
```

The diagram is the target architecture, not the current implementation. Local
filesystem paths in `UploadJob` do not work across machines. Multi-host needs a
staging adapter backed by object storage, direct resumable multipart uploads,
checksums, lifecycle cleanup, and authorization-bound object keys. The file lock for
Telethon is host-local; horizontal user-client processing needs multiple independent
Telegram sessions, distributed leases, routing, health tracking, and rate-limit policy.

Provider-neutrality means programming against an S3-compatible interface and standard
PostgreSQL/Redis protocols, not pretending infrastructure has no operational behavior.
Cloudinary is a poor staging fit because arbitrary-file, short-lived handoff objects
are the requirement, not image/video transformation.

## 18. Capacity and performance

The upload path moves bytes twice: client to staging/Django, then staging to Telegram.
Synchronous small upload avoids queue delay but not the two-hop network path. Direct
browser-to-object-storage multipart upload is the future multi-host optimization.

Main limits and bottlenecks:

- 2 GiB application upload limit.
- 20 MiB current bot threshold under hosted Bot API retrievability constraints.
- One serialized Telethon session for larger files and backup forwarding.
- Django receives upload bytes before Telegram transfer.
- Local staging capacity and cleanup determine failure tolerance.
- No measured throughput, concurrency envelope, or capacity model exists yet.

## 19. Trade-offs and decisions

| Decision | Benefit | Cost |
| --- | --- | --- |
| Telegram as data plane | Low application disk persistence; familiar durable provider | Provider limits, opaque failures, no transactional API, policy/ToS dependency |
| Private by default | Limits accidental disclosure | Sharing requires explicit management |
| 20 MiB bot threshold | Keeps bot-stored content retrievable via hosted API | More work serialized through user session |
| Durable staging | Worker can retry without user resending | Temporary storage, second hop, shared-storage problem |
| SQL-authoritative jobs | Status survives broker result outage | State reconciliation is application responsibility |
| One Telethon session lock | Prevents session corruption | Serializes large/user-client operations |
| Replica lineage | Can recover from surviving copy and audit source | Does not provide content version history |
| Soft deletion | Recovery and audit | Retains sensitive bytes and storage liability |
| Retention flag | Deployment controls legal/product policy | Global switch cannot express tenant policy |
| Explicit purge | Avoids silent destruction | Requires operator/user action and reconciliation |
| Native encrypted DB snapshots | Restorable engine-native artifacts | Key management, pg_dump/runtime dependencies |
| Modular monolith | Locality and simpler authorization | Scaling individual paths needs deliberate worker queues/adapters |

## 20. Known gaps and recommended next design work

These are baseline gaps, not the conversation's roadmap numbering. Items 2 and 4-7
have an implemented baseline described in section 24; the list below identifies the
parts that remain unimplemented or require a live deployment exercise. Client-side
hashing is explicitly deferred.

1. S3-compatible staging is implemented and unit-tested; production still needs an
   integration exercise against the chosen object-store provider and credentials.
2. Add resumable browser uploads under roadmap item 3. Server-side SHA-256 during
   receipt and staging verification is planned under item 5; browser/SDK client-side
   hashing remains deferred, so do not claim end-to-end original-file verification.
3. Database-backed bot leases and bot/channel health are implemented. Measured
   provider-specific rate-limit policy remains outstanding.
4. Implement the local Bot API gateway adapter, health checks, migration/logout tooling,
   configurable base URL, and hosted/local capability negotiation.
5. The current owner supports bounded parallel sends for one session in one process.
   Create a multi-account/session gateway before horizontal scaling.
6. Add metrics, tracing/correlation IDs, alerts, backup freshness SLOs, and dashboards.
7. Run and record live upload/download/replica/database recovery drills.
8. Define resource-specific deletion policy for users, bots, keys, channels, jobs, and
   audit records. Only files currently have a soft-delete lifecycle.
9. Upgrade vulnerable frontend dependencies under a controlled compatibility pass.
10. Rotate exposed credentials and rewrite leaked Git history with coordinated force-push.
11. Add tenant/company/region feature policy only after a tenant data model and precedence
    rules are designed.
12. Decide whether content versioning is a product requirement; RAIC currently protects
    copies of the current file, not historical revisions.
13. Add a browser upload timeout/cancellation policy and bound simultaneous file uploads;
    current XHR uploads can wait indefinitely and a selection starts every file at once.
14. Add transient-error retry with exponential backoff and jitter to SDK upload polling;
    one temporary status failure currently aborts the wait.
15. Reconcile SDK release metadata: package metadata reports 0.2.0 while the importable
    `__version__` and some web documentation still report 0.1.0.
16. Expand browser end-to-end/accessibility tests beyond the current focused component
    tests, including menus, keyboard operation, session expiry, upload cancellation,
    sharing, and real backend integration.

## 21. Verification evidence

At the time of the latest recovery changes, the project reported 193 Python tests,
six frontend behavior tests, Django checks, TypeScript checking, ESLint, and a Vite
production build passing. Tests force isolated SQLite, in-memory Celery/broker settings,
temporary session/staging paths, fake credentials, and blocked external sockets.

This evidence is strong for deterministic application behavior but does not replace
live Telegram, Redis, PostgreSQL, S3, failover, scale, or disaster-recovery drills.

## 22. Public interface catalog

| Interface | Authentication | Purpose |
| --- | --- | --- |
| `/auth/signup/json/`, `/auth/login/json/`, `/auth/google/json/` | Credential-dependent | Establish browser identity |
| `/auth/session/`, `/auth/csrf/` | Session/anonymous bootstrap | Read session state and establish CSRF cookie |
| `/auth/settings/*` | Session + CSRF for mutation | Profile, password, preferences and session revocation |
| `/api-key/generate/`, `/api-key/delete/` | Session + CSRF | Create raw key once or revoke it |
| `/api-keys/json/` | Session | List masked key metadata |
| `/files/upload/` | API key | Backward-compatible sync/async upload |
| `/files/upload/session/` | Session + CSRF | Dashboard asynchronous upload |
| `/files/upload/status/{task_id}/` | Original owner/key | Durable upload status |
| `/files/upload/retry/{upload_id}/` | Original owner/key | Retry a failed staged job |
| `/files/list/`, `/files/uploaded/json/` | API key / session | Owner's active files |
| `/files/view/{file_id}/`, `/files/download/{file_id}/` | Owner or active share | Stream authorized content |
| `/files/share/{file_id}/` | Owner/key + CSRF as applicable | Public/timed sharing policy |
| `/files/delete/{file_id}/` | Owner/key + CSRF as applicable | Soft-delete to recycle bin |
| `/files/trash/`, `/files/restore/{file_id}/` | Owner; staff after deadline | List and restore retained files |
| `/files/purge/{file_id}/` | Owner + eligible policy/deadline | Erase all known bytes, retain audit |
| `/files/replicas/{file_id}/*` | Owner | Inspect/remove extra copies |
| `/files/backup/`, `/files/backup/status/{run_id}/` | Staff+CSRF or internal token | Queue and inspect backup runs |

Feature flags may return a structured 403. Provider failures are sanitized before
they reach callers. Exact request/response examples remain in server/SDK READMEs and
tests; source URL configuration is authoritative if this table becomes stale.

## 23. Operator interfaces

| Command | Behavior |
| --- | --- |
| `list_feature_flags` | Print effective global controls without credentials |
| `sync_bot_from_env` | Validate Telegram bot tokens and synchronize Bot rows |
| `add_bots_to_channels` | Provision configured bot membership |
| `requeue_upload_jobs` | Guarded redispatch of failed jobs with retained staging |
| `recovery inspect` | Read recovery state; supports scoped selection |
| `recovery backup` | Dry-run by default; create scoped replica run with `--execute` |
| `recovery restore` | Dry-run by default; staff actor and optional destination |
| `recovery reconcile` | Verify an uncertain known replica/message |
| `recovery unlock` | Clear an exact stale operation token with actor/reason audit |
| `recovery abandon-run` | Mark an abandoned pending/processing run failed |
| `recovery purge` | Dry-run by default; policy-bound expired-byte erasure |
| `database_backup create` | Dry-run by default; native snapshot, encryption, optional S3 |
| `database_backup decrypt` | Authenticate/decrypt to a new drill file, never live overwrite |

Operator commands are powerful administrative interfaces. Run them with a separately
authenticated OS account, capture their output, and stop conflicting workers before
manual reconciliation or lock surgery.

## 24. Upload and distributed execution architecture

Status: implemented baseline plus remaining design work. This section integrates
roadmap items 2 and 4-7. Durable staging, operation records, attempts, outbox
publication, server-side digest verification, leases, scheduling, bot health,
reconciliation, filesystem/S3 staging and a bounded one-session owner are implemented.
The deferred elements are explicitly called out below. Exact controls and safe
defaults live in [the upload configuration guide](../guides/UPLOAD_CONFIGURATION_GUIDE.md).

### 24.1 Scope and guarantees

| Roadmap item | Implemented responsibility and remaining work |
| --- | --- |
| 2 | Compatible synchronous and staged async uploads. Optional direct mode is configured but not yet wired. |
| 4 | Durable attempts, outbox, guarded transitions and automated reconciliation. Full staff review UI remains item 12. |
| 5 | Server SHA-256, phase transitions and scratch limits. Live metrics/tracing and byte-progress publication remain item 12. |
| 6 | Shared leases, bot/channel health, fairness and byte budgets. Provider-specific measured rate policies remain outstanding. |
| 7 | Filesystem/S3 staging, worker registration and one-session owner. Enforced eligible-worker routing, multi-account gateway and live multi-host exercise remain outstanding. |

An attempt is one execution of a logical upload job. An outbox is a database register
of work that must be published. A reservation grants temporary resource ownership;
its expiry is not proof that an external operation stopped. Reconciliation means
investigating whether Telegram accepted an operation whose response was lost.

Success requires verified Telegram message evidence plus committed database result.
Automatic deletion of accepted staging requires both. A failed or uncertain upload
retains its source; age alone does not authorize deletion. Duplicate task delivery
must not grant duplicate send permission. Exactly-once Telegram side effects cannot
be guaranteed because Telegram and PostgreSQL do not share a transaction.

### 24.2 Components and data flow

```mermaid
flowchart LR
    C[Browser or SDK] --> D[Django receipt and admission]
    D --> S[Private staging: S3 or filesystem]
    D --> P[(PostgreSQL jobs and outbox)]
    Q[Fair scheduler and publisher] --> P
    Q --> R[Redis and Celery delivery]
    R --> W[Eligible transfer executor]
    W --> S
    W --> P
    W --> B[Bot HTTP transport]
    W --> O[Private user session owner]
    B --> T[Telegram]
    O --> T
    V[Reconciler and cleanup] --> P
    V --> O
    V --> S
```

PostgreSQL owns durable state, scheduling counters and reservations. Redis carries
delivery and disposable progress; losing a progress key cannot erase a job or
authorize resend. No file bytes go in a Celery message. Keep the modular Django
application, extracting focused upload services behind existing task entry points.
Preserve `upload_large_file_task(upload_job_id)` and its registered name.

### 24.3 Proposed data relationships

```mermaid
classDiagram
    class UploadJob {
        operation_id
        owner_id
        phase
        state_version
        current_attempt_id
        stored_file_id
    }
    class UploadAttempt {
        attempt_number
        generation
        send_intent_at
        provider_receipt
        outcome
    }
    class StagedObject {
        backend_alias
        object_key
        source_version
        size_bytes
        server_sha256
        readiness
    }
    class DispatchOutbox {
        delivery_id
        next_publish_at
        publication_state
    }
    class ResourceLease {
        owner_incarnation
        generation
        expires_at
    }
    class ResourceSlot {
        resource_type
        resource_id
        slot_number
        quarantine_state
    }
    UploadJob "1" --> "0..*" UploadAttempt
    UploadJob "1" --> "0..*" StagedObject : versioned sources
    UploadAttempt "1" --> "0..*" DispatchOutbox
    UploadAttempt "1" --> "0..*" ResourceLease
    ResourceSlot "1" --> "0..*" ResourceLease : historical grants
```

At most one current grant per slot, one current authorized attempt per job, and one
final result per logical upload. Worker registrations identify process incarnation,
storage domains and transport capabilities. Bot/channel health, scheduling accounts,
operation receipts and redacted events support selection and recovery. Historical
task IDs remain aliases to the logical job, preserving existing polling URLs.

### 24.4 Receipt, backend selection and cleanup

Default dashboard uploads are staged, including small files. With no S3 configuration,
use filesystem storage. S3 is preferred for multiple hosts. Filesystem storage is
disk, not RAM, and containers/servers need explicit mounts or eligible-worker routing.

Write bounded chunks to a unique partial receipt; complete and verify it before
202 acceptance. Register receiving state so orphaned objects can be reconciled.
S3 multipart completion is separate from browser resumability. Do not treat an ETag
as SHA-256. Workers initially materialize S3 sources to bounded private scratch files
where existing transports need paths, then verify size/digest before sending.

S3 outage fallback to filesystem is explicitly enabled only when a worker can read
that domain. A half-consumed request cannot automatically be replayed into another
backend. Failure before complete durable receipt returns an admission/receipt error,
not a misleading accepted background job.

Accepted failed/review sources have no age-based automatic deletion. Incomplete,
never-accepted receipts may expire after proving no live claim. Delete successful
sources by immutable key/version after committed success, then release storage quota.
Failed cleanup retries independently and does not turn success into upload failure.

### 24.5 Phases, retries and uncertainty

| Phase | Display | Compatibility status |
| --- | --- | --- |
| receiving | Receiving file | pending |
| validating | Checking file | pending |
| queued | Waiting for upload slot | pending |
| transferring | Sending to Telegram | processing |
| confirming | Confirming storage | processing |
| reconciling | Checking upload outcome | processing |
| retry_wait | Waiting to retry | pending |
| review_required | Review required | failed |
| failed | Upload needs attention | failed |
| completed | Stored successfully | success |

`retry_allowed` is enforced from evidence, not inferred from compatibility status.
Persist transitions once, not per poll. Throttle byte progress in Redis; before a
server job exists, device reception progress is necessarily browser-local.

Save accepted job plus outbox together. Publication may repeat after an acknowledgement
loss; guarded consumers do not repeat sends. Save send intent before the provider
call, receipt promptly afterward, and final file/job state atomically after verification.
A generic timeout after transmission must not trigger fallback to another bot.

Three proposed automatic retries follow confirmed retryable failure, after 5, 15
and 45 seconds plus jitter. Provider-mandated waits are minimums. Retry eligibility
is stored, never implemented by sleeping while holding capacity. Reconciliation has
its own bounded probe schedule and escalates unresolved outcomes to staff review.

Verification uses known message IDs or authorized, bounded correlation lookup where
available. No match does not prove non-delivery. Staff can attach verified evidence,
repeat verification, or explicitly authorize a resend with recorded duplicate risk.
Do not automatically delete discovered duplicate messages. Retain evidence and source.

### 24.6 Scheduling and reservations

Weighted deficit round robin allocates size-based scheduling credit among active
users and service classes. It decides which whole operation starts; it is not exact
bandwidth fairness or a promise that Telegram uploads can be paused like CPU tasks.
Active-byte budgets separately bound total sizes of running operations.

Proposed test defaults: four deployment transfers, two per worker, one per bot, two
per channel and two per user; user/global active-byte budgets of 4/8 GiB. Weights
favor interactive work 4:1 over background, with background service protected from
starvation. Eligible aged jobs receive a bounded capacity-draining opportunity so
new small files cannot continually occupy every opening. All values are configurable,
validated against file acceptance limits, and must be benchmarked.

Atomically acquire required capacity in fixed order or acquire none. No network I/O
under database locks. A dispatch grant has a short claim window; running grants use
an illustrative 90-second TTL renewed every 20 seconds. A fencing generation rejects
stale mutations. Renewal is batched per worker's actual active operations.

Expired ownership triggers investigation. Before-send work may safely requeue;
potentially sending work quarantines affected capacity until recovery or explicit
review. TTL cannot cancel Telegram. A late receipt is evidence, not permission for
the old worker to overwrite a newer result. Reclaiming bot capacity and resending
the same file are separate decisions.

Per-resource health distinguishes invalid bot credentials, channel membership loss,
rate limits and worker failure. Downloads and RAIC participate where resources overlap.
Byte pacing, memory budgets and scratch quotas are separate controls. A global
multi-host limiter cannot be implemented by giving each host the full global allowance.

### 24.7 Compatibility and user interfaces

Preserve the observed API behavior: default small uploads return final metadata;
default large and explicit asynchronous uploads return 202. Retained spool and shared
attempt rules protect synchronous execution too. Add explicit bounded waiting after
receipt and optional direct mode, disabled by default with a proposed 5 MiB ceiling.
Never silently convert an async caller into a long unretained direct request.

Keep SDK `upload()` final-result oriented and its existing upload/status/retry methods.
Add optional idempotency, canonical job lookup, phase/review details and safe polling
recovery. New status fields include phase, state version, safe reason, retry permission,
progress freshness and polling advice. Existing task-ID URLs continue resolving jobs.

Frontend resumes recorded jobs after reload, polls read-only backend state, updates
file lists only on committed success, and distinguishes stopping a local wait from
cancelling server work. Review and failed states offer only authorized actions.
Replacement bytes require a confirmed unusable source and no uncertain active send;
record a new source version under the existing logical operation.

### 24.8 Multiple-host deployment and session owners

Deploy stateless web instances, shared PostgreSQL/Redis, accessible staging and
capability-routed workers. Each Telegram user session has one exclusive owning
process with private authenticated operation submission, bounded queues and durable
receipts. Route all consumers of that session, including verification, deletion,
downloads and RAIC, through its owner to avoid bypasses.

Multiple independently authorized sessions may run in parallel. Start conservatively
with one operation per session; increase only after testing. Transfer capacity is
charged at the executor actually doing the work, not blindly twice at the dispatcher
and session owner. A Local Bot API gateway remains separate item 1 software.

Moving the same session to another host requires confirmed old-owner shutdown or
infrastructure fencing. Lease expiry alone cannot stop an isolated old Telegram
connection. Independent sessions can serve other eligible work during recovery;
automatic concurrent reopening of one session is not allowed.

### 24.9 Security, observability and deferred work

Recheck owner/key authority and destination permission before new sends. Keep staging
private, redact credentials and object paths, constrain owner-service operations,
and preserve mandatory security checks regardless of feature flags. Staff recovery
actions require reason, actor and expected state version.

Server staging computes SHA-256 and keeps timing/phase evidence. Browser resumable
receipts are implemented: the client creates a receipt, sends bounded chunks with a
server-confirmed offset, and finalizes once. The receipt-to-job handoff has a durable
idempotency key, so repeating finalization cannot create another logical job.
Expired partial receipts are removed by Celery Beat. Browser and SDK client-side
SHA-256 remain deliberately deferred. Local Bot API integration is implemented as a
configurable endpoint and optional `file://` transport, but running the gateway and
proving it against real Telegram are operational prerequisites. Item 11 credential
work remains an operational prerequisite for controlled live drills.

Operational alerts are now durable database records. Bot and user-session upload
failures create deduplicated alerts, and Celery Beat can deliver them to a configured
private superadmin Telegram chat. The Django admin provides inspection. A complete
superadmin dashboard, metrics/tracing, recovery notifications, and independent
external outage checks remain item 12 work. Telegram outages can block Telegram
alerts, so secondary delivery is a deployment decision, not an assumed guarantee.

### 24.10 Delivery, validation and confirmation

Implement additive records and storage first, then outbox/typed outcomes/recovery,
then leases and the complete fairness policy, then compatibility/progress and SDK/UI,
then exclusive session owners and multi-host rollout. See the execution plan for
commit boundaries and exact failure tests. Do not mix old unguarded workers with new
attempt ownership: pause admissions, drain/classify, migrate, deploy and reopen.

Required evidence includes duplicate delivery, publish acknowledgement loss, worker
death around Telegram acceptance, failed DB commit, corruption, stale ownership,
quota contention, aged large-job fairness, session-owner isolation and cross-host
recovery. Use PostgreSQL concurrency tests and measured memory/latency in addition
to isolated unit tests. No production scale or speed claim follows from mock tests.

The implementation baseline is complete and covered by the repository test suite.
Before production rollout, run the release-gate scenarios against PostgreSQL, Redis,
the selected staging provider and real Telegram test channels. Convert the current
documents to PDF only after that deployment exercise, so the exported artifact does
not overstate unverified live behavior.
