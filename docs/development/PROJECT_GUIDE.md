# Understanding TeleStore: A Complete Project Guide

Date: 2026-09-13

This guide teaches the project from first principles. Read the system-design document
when you need an architect's reference; read this guide when you want to understand
what happens, why it happens, and how the pieces fit together.

## Part I: the idea in plain language

TeleStore lets a person upload, retrieve, share, delete, and recover files without
keeping those file bytes permanently on the application server. Telegram channels
hold the bytes. TeleStore holds the meaning around those bytes:

- who owns the file;
- which Telegram message contains it;
- whether it is private or shared;
- whether a background upload has completed;
- which replicas exist;
- whether it was deleted and can be restored;
- what an operator did during backup or recovery.

An analogy is a library catalog. Telegram is the building containing the books.
TeleStore is the catalog, membership desk, access policy, courier, and audit log.
Losing the catalog would be serious even if every book still existed, which is why
the database has its own backup mechanism.

## Part II: the moving parts

### Django

Django is the server application. It receives HTTP requests, authenticates people
and API keys, validates ownership, writes metadata, produces URLs, and returns JSON
or streamed file responses.

### React

React is the browser interface. It provides login, signup, dashboard, file upload,
file management, sharing, API-key management, settings, analytics, documentation,
and recycle-bin screens. It talks to Django; it never talks directly to Telegram.

### Python SDK

The `telestore` package gives another Python program a simple client. It sends an
API key, uploads files, polls jobs, resumes downloads, controls sharing, and uses
the recycle-bin/recovery endpoints.

### Relational database

SQLite is the convenient local default. PostgreSQL is the intended production
database. The database does not normally contain file bodies. It contains users,
keys, locations, jobs, policies, replica records, and audits.

### Redis and Celery

Redis is a broker: it carries a message saying “worker, process upload job 123.”
Celery is the worker system that consumes that message. A broker is not the source
of truth for the upload: the database job record is.

### Telegram bots and Telethon

A Telegram bot uses the Bot API. It is convenient and poolable. Telethon uses a
dedicated Telegram user account through MTProto and supports larger transfers.
The current user session is serialized by a lock to prevent its local session file
from being used concurrently in unsafe ways.

### Staging

Staging is a temporary file on disk. The web request writes received chunks there;
a worker opens the same path later. It is a handoff and retry buffer, not permanent
customer storage. A successful upload removes it. A failed upload retains it so an
explicit retry can proceed without asking the client to upload the bytes again.

## Part III: joining and identity

### Account creation

A person may register using a password or Google identity when enabled. New users
are assigned to a dining room. A dining room groups at most five users and points
to Telegram channel configuration.

Password authentication uses Django's password hashing and session machinery.
Google login verifies the credential and binds the account using Google's stable
subject identifier. An existing password account is not silently captured merely
because a Google token reports the same email.

### Sessions versus API keys

A session is for a browser. Django stores a session cookie and requires a CSRF token
for state-changing requests. CSRF protects against another website tricking a logged-
in browser into making an unwanted request.

An API key is for code. It is a bearer credential: possession proves authority.
The raw key is displayed only once. TeleStore stores a SHA-256 hash, a prefix, and
the last four characters. Listing keys therefore shows a safe mask, not the secret.

## Part IV: what happens during upload

### Step 1: admission

The request must be authenticated, the feature must be enabled, a file must exist,
and its size must not exceed 2 GiB. TeleStore resolves the owner's dining room and
destination channel.

### Step 2: choose synchronous or asynchronous work

The browser dashboard uses asynchronous jobs. API callers can request asynchronous
work. Small API uploads can remain synchronous for backward compatibility. Large
uploads become asynchronous because keeping one HTTP request open across a long
Telegram transfer is fragile.

```mermaid
flowchart TD
  Start[Authenticated upload] --> Size{At most 2 GiB?}
  Size -- No --> Reject[Reject before Telegram]
  Size -- Yes --> Async{Dashboard, large, or async requested?}
  Async -- No --> Immediate[Temporary file + immediate bot attempt]
  Immediate --> Bot{Bot succeeds?}
  Bot -- Yes --> Stored[Commit StoredFile]
  Bot -- No --> User[User-client fallback]
  User --> Stored
  Async -- Yes --> Stage[Write durable staging file]
  Stage --> Job[Create UploadJob + dispatch]
  Job --> Route{At most 20 MiB?}
  Route -- Yes --> BotTask[Bot worker, user fallback]
  Route -- No --> UserTask[Serialized user-client worker]
  BotTask --> Stored
  UserTask --> Stored
```

### Step 3: bot routing

For files up to 20 MiB, a worker selects a usable bot with the lowest recorded file
count. It checks cooldown and cached channel membership, then calls `sendDocument`.
If bounded bot attempts fail, the user client is the fallback.

Why 20 MiB instead of Telegram's larger upload number? TeleStore also needs to get
the file back. Under Telegram's hosted Bot API, the conservative route keeps bot-
stored files within the hosted download capability. A self-hosted local Bot API
gateway could change this, but that adapter is only designed, not implemented.

### Step 4: large-file routing

Over 20 MiB, the dispatcher preserves the existing public task name
`upload_large_file_task`. It uploads using Telethon. The session lock means that two
large files do not corrupt the same session; one waits while the other owns it.

### Step 5: completion

Telegram returns message/document identifiers. TeleStore creates the `StoredFile`,
associates it with the upload job, marks success, and removes staging. The browser
polls until this happens. Browser progress reaching 100% means Django received the
bytes; “stored” means Telegram accepted them and metadata committed.

### Failure and retry

A failed job retains staging. Status explains whether dispatch failed, the staged
file vanished, pending exceeded its threshold, or processing has no completion.
Only a failed job can be retried. This prevents a user from duplicating a task that
may still be running. A retry gets a new task identity but reuses the same job/bytes.

## Part V: listing, reading, and downloading

Normal file queries automatically exclude soft-deleted records. Owners can list
their active files through browser session or API key.

When a download arrives, Django first decides whether the caller is allowed. It then
selects bot or user transport based on how the file was stored and what is safely
retrievable. Bytes are streamed to the client instead of being loaded all at once.

HTTP Range requests ask for a byte interval, such as “start at byte 1,000,000.” The
SDK uses this to resume a partial destination. It writes to a temporary `.part` file
and replaces the final destination only when the length is correct.

One caveat matters: asking SDK `download()` to return `bytes` necessarily builds the
whole value in memory. For large files, always provide a destination path.

## Part VI: private files and sharing

Every file begins private. The stable view/download URL alone does not authorize an
anonymous person.

An owner can choose:

- private: only owner authentication works;
- public without expiry: stable URL works for anyone until revoked;
- public with expiry: signed links work until the encoded deadline.

A signed link is timed. Its signature detects changes to the file, access mode,
deadline, or version. The view token cannot be silently changed into a download
token. Deleting/restoring increments the share version, invalidating old signed URLs.

For an anonymous click, Django loads only an active file, validates sharing/token,
rejects expired or invalid access, fetches Telegram bytes, and streams them. Telegram
credentials and channel locations are never sent to the visitor.

## Part VII: RAIC explained

RAIC is the project's name for replicated Telegram storage. Suppose the target is 3:

```text
Primary channel A: original message
Backup channel B: replica 1
Backup channel C: replica 2
Backup channel D: replica 3
```

That is one primary plus three backup copies. The target does not mean “make 3 new
copies every day.” It means “try to maintain the configured replica inventory.”

Each backup destination must already exist and be configured. During a run, TeleStore
checks known messages. Verified copies are skipped. Confirmed missing copies may be
recreated from the primary or another verified replica. Each source relationship
records a generation number.

Generation answers “which copy did this descend from?” It does not answer “what did
the file contain yesterday?” TeleStore currently has replication, not versioning.

### Why ambiguous outcomes are special

If Telegram times out, the copy may actually exist. Repeating immediately might make
a duplicate. TeleStore marks the outcome uncertain and requires reconciliation.
This is a common distributed-systems rule: unknown is different from failed.

### Backup runs

A `BackupRun` has a cutoff, optional scope, counters, status, and errors. Runs may be
started by an operator or schedule. Files are processed in batches. Some files can
succeed while others fail; the run then reports partial rather than claiming success.

Scheduling is off by default. Enabling it before destinations and a recovery drill
would generate activity without proof that restoration works.

## Part VIII: recycle bin and permanent deletion

Soft deletion is implemented for files only.

```mermaid
flowchart LR
  Active -->|Delete| Bin[Recycle bin]
  Bin -->|Owner restores before deadline| Active
  Bin -->|Deadline expires| Admin[Administrator-only recovery]
  Admin -->|Staff restores| Active
  Admin -->|Retention true| Keep[Bytes retained]
  Admin -->|Retention false + explicit purge| Gone[Telegram bytes erased; audit retained]
```

Deleting a file immediately removes it from normal lists, blocks view/download,
disables public access, and invalidates signed links. The bytes stay for recovery.

The default recovery window is 60 days. The owner can restore during it. After it,
staff may restore through the off-app process. Permanent deletion is possible only
after the deadline and only when deployment policy allows it. The operation checks
all known copies, blocks on uncertain or legacy-unmapped locations, erases replicas
then primary, verifies absence, and retains the audit/tombstone record.

Deleting one extra replica is different. The owner may remove an N-1 copy only if
another verified source remains. The replica is suppressed so the next scheduled
run does not recreate the owner's deliberate deletion.

Users, API keys, bots, channels, jobs, and audit rows do not yet have complete soft-
delete lifecycles. Referenced users/channels are protected from cascading removal,
but this is a safeguard rather than a general recycle bin.

## Part IX: backing up the database

RAIC protects file copies. It does not protect the catalog. Database backup is a
separate management command.

The command creates an engine-native SQLite or PostgreSQL snapshot, encrypts it with
AES-256-GCM, and may upload the encrypted result to a private S3-compatible bucket.
AES-GCM both hides the content and detects tampering. SHA-256 in the manifest verifies
the decrypted plaintext.

The command refuses to overwrite output. Decryption writes a new drill file; it does
not replace the live database. This is deliberate: automated in-place restore could
destroy a healthy database after a mistaken command.

The encryption key is itself critical infrastructure. If it leaks, snapshots leak.
If it is lost, snapshots cannot be recovered. Store historical keys in a secret
manager and test recovery from an independently stored archive.

## Part X: feature flags

Feature flags are startup configuration that can turn deployment-wide behavior on
or off. They are useful for rollout and incident containment. They are not permission
checks and cannot weaken ownership, authentication, CSRF, hashing, or signatures.

The current flags are global. A future per-user/company/region system needs a tenant
model, precedence rules, audit history, caching, worker context, and a trustworthy way
to determine region. None of that should be inferred from a request parameter.

## Part XI: how deployment changes the design

### One machine

Run Django, Redis, Celery worker, and optionally Beat on the same machine. PostgreSQL
is preferable for production; SQLite remains useful for development. Local staging
works because Django and worker see the same filesystem. The Telethon lock also works
because every process sees the same lock path.

For a public deployment, put an HTTPS reverse proxy/load balancer in front, set
`DEBUG=False`, configure allowed/trusted origins, use secure cookies, and keep all
credentials in environment/secret storage. Back up PostgreSQL independently.

### Several containers on one host

Containers can still share one mounted volume for staging and the Telethon session.
Keep Beat single. A dedicated Celery queue for user-session work makes contention
visible. This increases process isolation, but the host remains one failure domain.

### Several machines

The current local staging and file lock are insufficient. Web machine A may save a
path that worker machine B cannot open. Likewise, two host-local locks do not protect
one Telegram session.

The future design uses:

1. S3-compatible temporary staging with resumable multipart upload and lifecycle expiry.
2. A database/object key instead of a local path in the upload job.
3. End-to-end checksums and an explicit finalize operation.
4. Distributed bot leases and health/rate-limit state.
5. A dedicated gateway with multiple independent user sessions and deterministic routing.
6. Managed PostgreSQL and Redis, central logs, metrics, alerts, and traces.

The self-hosted Telegram Bot API gateway is separate software. TeleStore would call
it instead of Telegram's public Bot API. It can run locally in Docker for development
or privately on a server in production. Existing bots must be logged out from the
hosted endpoint before local use. This project has a plan for that integration but
does not implement configurable gateway transport today.

## Part XII: security habits for operating TeleStore

- Never commit `.env`, session files, databases, staging content, Celery schedules,
  decrypted snapshots, or real tokens.
- Treat every credential ever committed or shown publicly as compromised; rotate it.
- Use separate development and production bots, databases, Redis, channels, and keys.
- Do not expose Vite, Vitest UI, Redis, PostgreSQL, or a local Bot API gateway publicly.
- Keep backup channels private and grant the minimum Telegram permissions required.
- Test restore, not merely backup creation.
- Preserve old database encryption keys for old archives during rotation.
- Monitor staging capacity, job age, backup freshness, uncertain outcomes, and lock age.
- Use destination paths for large SDK downloads.
- Review permanent-deletion policy with legal/product requirements before disabling
  final-copy retention.

## Part XIII: what the test suite proves

The tests exercise authentication, API keys, upload state and retry, status ownership,
sharing/expiry, download ranges, session locking, feature controls, RAIC verification,
soft delete, restore, purge, database encryption, SDK contracts, and core UI behavior.

Tests run with fake credentials, isolated SQLite, temporary staging/session paths,
in-memory task infrastructure, and blocked external sockets. This prevents accidental
production traffic and makes failures reproducible.

Tests do not prove Telegram availability, production network behavior, high concurrency,
cloud volume semantics, PostgreSQL/S3 disaster recovery, or real-world performance.
Those require controlled integration, load, and recovery drills.

## Part XIV: how the project evolved

Git history explains why some legacy names and files remain:

- The 2025 commits established the Django project and authentication shell.
- Early 2026 added Telegram file handling, dining rooms, the first RAIC design,
  Python SDK, API-key dashboard, React frontend, and Google authentication.
- September 2026 isolated tests and removed runtime artifacts from the current index.
- Upload hardening then added hashed keys, private files, signed sharing, durable jobs,
  task claims, retry, bot pooling, frontend feedback, and SDK compatibility.
- Session ownership and large-download commits added the single-host Telethon lock,
  server streaming, Range support, and resumable SDK downloads.
- Recovery commits replaced unsafe legacy backup internals with replica/run/event
  records, soft deletion, restoration, controlled purge, encrypted DB snapshots,
  recycle-bin UI, and SDK recovery methods.
- The current head also contains documented environment examples. Historical secrets
  and runtime artifacts may remain in old Git objects even though current ignore rules
  exclude them; rotation and coordinated history rewriting remain outstanding.

This evolution is why `core/raic` now acts mainly as a compatibility facade, why old
single-backup fields remain for migration, and why original Django templates coexist
with the React application.

## Part XV: code-reading map

Read in this order:

1. `core/models.py`: learn the nouns and invariants.
2. `TeleStore/settings.py` and `core/features.py`: learn configuration and policy.
3. `authentication/views.py`: learn session and identity behavior.
4. `files/urls.py`, then `files/views.py`: learn the public file interface.
5. `core/tasks.py`: learn asynchronous transitions and routing.
6. `core/telegram_utils.py`: learn provider calls, bot pool, lock, and streaming.
7. `core/recovery.py`: learn verification, replicas, restore, and purge.
8. `files/recovery_views.py`: learn owner/operator recovery authorization.
9. `core/database_backup.py` and commands: learn independent metadata recovery.
10. `sdk/python/telestore/client.py`: learn the consumer contract.
11. `frontend/src/App.tsx` and pages: learn user workflows.
12. Tests and migrations: learn promised behavior and historical data changes.

Legacy Django templates and static JavaScript remain in the repository, but the active
browser routes serve the React application. Treat them as migration-era code until a
deliberate removal audit confirms nothing depends on them.

## Part XVI: roadmap items 1–10

There is no authoritative roadmap file that defines every number. This table
reconstructs the working roadmap from the conversation, commit order, repair notes,
and architecture documents. **Items 1-6 need confirmation** before they become sprint
scope; do not treat their reconstructed labels as an approved product specification.

| # | Item | Implemented | Outstanding execution/design |
| --- | --- | --- | --- |
| 1 | Hosted/local Bot API gateway (needs confirmation) | Configurable Bot API base URL and local `file://` transfer mode are implemented | Install/private-network the gateway, bot logout/migration tooling, health checks, integration tests and rollout |
| 2 | Hybrid direct/staged routing and thresholds (needs confirmation) | Explicit bounded direct API path and asynchronous staged path exist | Final tunable policy and real performance evidence |
| 3 | Resumable browser-to-staging sessions (needs confirmation) | Browser receipt create/chunk/offset-resume/finalize and expiry cleanup are implemented | Direct presigned multipart staging and real browser/proxy interruption drills |
| 4 | Complete upload state/reconciliation model (needs confirmation) | Durable basic states, task identity, stuck reasons and retry exist | Provider-unknown reconciler, correlation IDs, stronger idempotency record |
| 5 | Upload integrity/progress/telemetry (needs confirmation) | Server checksum, browser chunk progress, phases and durable failure alerts exist | End-to-end client checksum, timing metrics, capacity and failure dashboards |
| 6 | Distributed bot leasing/health (needs confirmation) | Token sync, least-used selection, cooldown, membership cache, bounded fallback exist | Atomic leases, fairness/concurrency limits, rate metrics, multi-host contention tests |
| 7 | Horizontal architecture | Partially implemented | S3-compatible staging, distributed worker/bot/session leases and dedicated session queue are implemented; live multi-host and load/failure-domain tests remain required. |
| 8 | Safe Telethon session ownership | Single-host inter-process lock implemented | Live contention/stale-lock drill and lock-age monitoring; multi-host ownership belongs to item 7 |
| 9 | Large-download streaming and resumability | Server streaming, HTTP Range and SDK resume implemented and documented | Live large-file/range drill, reverse-proxy buffering verification, metrics; raw-byte SDK return remains memory-bound |
| 10 | RAIC, recovery, retention and database backup | Replica model/runs, recovery, recycle bin, policy-bound purge, SDK/UI and encrypted snapshots implemented | Apply live migrations, configure destinations/N/retention/key, PostgreSQL/S3 and Telegram recovery drills, scheduling and alerts |

Items 1-7 still contain meaningful production architecture work, with several useful
pieces already implemented. Items 8 and 9 are code-complete for the single-host model
but need live operational validation. Item 10 is implemented but deliberately not
configured or scheduled on live infrastructure. Credential rotation and Git-history
cleanup were later discussed as item 11 and remain outstanding operational work.

### Roadmap extension: item 12

Item 12 is monitoring, operational alerts, audit logs, and the superadmin dashboard.
The first alerting slice is implemented: deduplicated database records and optional
Telegram delivery for bot and user-session upload failures. The complete dashboard,
grouped incidents, recovery notifications, inspection command, metrics/tracing and
external availability monitor are not yet implemented. Independent monitoring must
detect outages of Django, Redis, and workers. Telegram delivery failures are kept in
the alert record; a second notification channel remains a deployment decision.

### Deferred consideration: client-side checksums

Decision recorded 2026-09-14: do not add client-side SHA-256 calculation to the
browser or Python SDK in the current work. Preserve current checksum behavior.
Revisit incremental client hashing, stream finalization, and replacement-byte
verification later, including CPU, memory, extra file reads, and SDK stream
compatibility. This deferral does not claim those mechanisms already exist.

## Part XVII: quiz

Try answering before reading the answer key.

1. What does Telegram store, and what does the TeleStore database store?
2. Why can browser progress reach 100% before a file is called stored?
3. What is the difference between `upload()` and `upload_async()` in the SDK?
4. Why may TeleStore refuse to retry a pending or processing upload?
5. Why is the current bot threshold 20 MiB?
6. What happens when two large uploads need the same Telethon session?
7. Is RAIC target 3 equal to three historical versions? Explain.
8. Why is an uncertain Telegram result not treated as an ordinary failure?
9. What happens immediately when an owner soft-deletes a file?
10. When can an owner permanently delete the file bytes?
11. Why do old signed links stop working after delete and restore?
12. Does RAIC remove the need to back up PostgreSQL/SQLite?
13. Why can local staging not support arbitrary workers on different machines?
14. What is the important SDK rule for large downloads?
15. Which security controls cannot be disabled by feature flags?
16. What must happen before periodic RAIC scheduling is enabled?
17. Does the current bot pool provide an atomic distributed lease?
18. What must be kept when rotating the database-backup encryption key?
19. What does the automated test suite not prove?
20. Which resources currently have a complete soft-delete lifecycle?

## Answer key

1. Telegram stores file bytes as messages. The database stores ownership, location,
   policy, jobs, sharing, replicas, retention, and audit metadata.
2. It means the browser-to-Django transfer finished; the worker may still be sending
   staging to Telegram and committing metadata.
3. `upload()` returns final `UploadedFile` and polls a pending job internally;
   `upload_async()` returns the pending job payload immediately.
4. The work may still be executing or may have succeeded with a delayed response.
   Repeating it could create duplicates. Explicit retry is limited to failed jobs.
5. It keeps bot-stored files retrievable within the hosted Bot API path. The larger
   upload limit is not the same as the hosted download limit.
6. One owns the file lock and the other waits or times out. This protects session
   integrity but limits throughput.
7. No. It means three backup copies in configured channels. Generation records copy
   lineage; it is not file-content version history.
8. A timeout cannot prove whether Telegram acted. Automatic resend might duplicate data.
9. It disappears from active lists, access and public sharing stop, old signed links
   are invalidated, and bytes remain for recovery.
10. After the recovery deadline, only when final-copy retention is disabled and every
    tracked location is safe to reconcile/delete.
11. Delete/restore increments `share_version`, which is part of the signed token.
12. No. RAIC protects bytes; the database catalog needs independent native snapshots.
13. A local path created on web host A does not exist on worker host B.
14. Provide a destination path, and use `resume=True` when appropriate. Returning raw
    bytes assembles the entire result in memory.
15. Authentication, ownership, CSRF, password/API-key hashing, and signature validation.
16. Apply migrations, configure valid destinations and policy, run a disposable-file
    backup/restore drill, verify access and content, then start one Beat scheduler.
17. Yes. Bot selection now acquires a database-backed cross-worker lease and records channel health; live load testing remains required.
18. Old keys needed to decrypt old archives, stored securely outside the application.
19. Live provider behavior, performance, high concurrency, cloud failures, and a real
    disaster restore.
20. Files only. Other resources have selected safeguards but not full recycle-bin policy.
