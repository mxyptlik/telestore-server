# Upload execution plan: roadmap items 2 and 4-7

Date: 2026-09-14
Status: implementation plan and completion audit. The baseline described here is
implemented through commit `591aa2a`; defaults remain initial engineering choices,
not measured production capacity or Telegram rate allowances. Deferred work is
called out explicitly rather than represented as complete.

Companion: [Scheduling and upload decision guide](../architecture/SCHEDULING_AND_UPLOAD_DECISIONS.md).
Current implementation reference: [System design](../architecture/SYSTEM_DESIGN.md).
Operator settings: [Upload configuration guide](../guides/UPLOAD_CONFIGURATION_GUIDE.md).

## Completion audit

| Item | Status | Evidence | Remaining work |
| --- | --- | --- | --- |
| 2 | Implemented | Compatible synchronous API uploads, staged async jobs, explicit bounded direct mode, dashboard polling and SDK final-result polling are covered by tests. | Production limit calibration and live provider drills remain. |
| 4 | Implemented baseline | `UploadJob`, `UploadAttempt`, `DispatchOutbox`, guarded claims, retries, reconciliation and review-required phases. | Operator review interface/alerts are item 12. |
| 5 | Partially implemented | Server SHA-256 staging verification, phase/timing fields, bounded scratch materialization, browser chunk progress and durable alerts are covered by tests. | Production metrics/tracing and a superadmin dashboard remain item 12. |
| 6 | Implemented baseline | Database resource slots/leases, byte budgets, fair dispatch, bot/channel health, worker heartbeats and session slots. | Calibrated Telegram rate policy and live load testing remain operational work. |
| 7 | Implemented baseline | Filesystem and S3-compatible staging adapters, worker registration, staging-domain records, dedicated queue and one-process bounded session owner. | Enforced eligible-worker routing, production multi-host/S3 exercise and a multi-account session gateway remain outstanding. |

## 1. Purpose and vocabulary

Build a recoverable upload pipeline with compatible API/SDK behavior, private
staging, meaningful progress, fair resource allocation, and explicit multi-host
deployment support. A file is stored successfully only when Telegram receipt is
verified and the owning file record is committed in the database.

- Job: one logical upload requested by an authenticated owner.
- Attempt: one execution of that job, with its own identity and outcome.
- Staging: retained temporary bytes available to a worker after the HTTP request.
- Dispatch: publishing a reference to work through Celery and Redis.
- Outbox: a database register of messages that still need publication.
- Lease/reservation: time-limited permission to use a resource.
- Fencing generation: increasing ownership number checked before state updates.
- Reconciliation: investigate an uncertain operation before deciding to resend.
- Admission: decide whether the deployment can accept or start more work.
- Idempotency: repeating the same request does not create another logical upload.
- MiB/GiB: binary units, respectively 1,048,576 and 1,073,741,824 bytes.

## 2. Scope and explicit decisions

| Item | Deliverable |
| --- | --- |
| 2 | Compatible synchronous/API and staged/async behavior, configurable route policy, optional small-file direct mode |
| 4 | Job/attempt register, transactional outbox, guarded transitions, safe retry, review and reconciliation |
| 5 | Server-side integrity, truthful progress, stage timing, bounded memory and operational metrics |
| 6 | Shared resource reservations, bot health, scheduling fairness, byte budgets and background capacity |
| 7 | S3/filesystem staging, shared PostgreSQL coordination, worker routing and dedicated session owners across hosts |

Decisions carried forward from the conversation:

1. Preserve `upload_large_file_task(upload_job_id)` and its registered task name.
2. Preserve SDK `upload()` returning `UploadedFile`; async helpers return jobs.
3. Dashboard acceptance uses durable staging and returns 202 before Telegram work.
4. S3 is the preferred multi-host backend. With no S3 configuration, use disk.
5. S3 outage fallback to disk is opt-in and requires proven worker access.
6. A job ID or Redis message carries references, never the file bytes.
7. Automatic cleanup of accepted staged content requires confirmed Telegram storage
   and a committed database result. Failure, review, or age alone cannot delete it.
8. Client-side SHA-256 is deferred in both browser and SDK. Do not introduce it here.
9. Backend phases describe evidence; timeouts do not prove provider failure.
10. Retryable confirmed failures and unknown outcomes follow different paths.
11. Include every scheduling control in this delivery; introduction is incremental
    for testing, not permission to leave fairness/byte budgets out of the release.
12. Item 12 owns Telegram superadmin alerts, audit inspection, external monitoring
    and the future dashboard. This delivery produces events and inspection tools
    needed for safe recovery; the full notification/UI platform remains item 12.
13. Local Bot API adapter and browser resumable receipt protocol are implemented;
    gateway installation and live multi-host drills remain operational work.
14. Preserve file privacy, sharing expiry, SDK read/resume, recycle bin, RAIC and
    retention policy. Do not broaden soft deletion across unrelated tables.

## 3. Verified baseline and changes needed

Code inspected for this plan:

| Location | Present behavior | Required change |
| --- | --- | --- |
| `core/models.py:UploadJob` | User/key, path, destination, task ID, four statuses, error and resulting file | Extend with backend/key, operation ID, phase/version; add attempts and resource records |
| `files/views.py:upload_file_view` | Small default API call is inline; large default and explicit async return 202 | Preserve this observed matrix; stale 50 MB docstring is not the contract |
| `files/views.py:upload_small_file_immediately` | Temporary local file; finally block deletes it even on failure | Share safe attempts/completion; retain default synchronous bytes on uncertainty |
| `files/views.py:create_upload_job` | Writes disk then database then publishes task | Receipt register, durable staging commit, outbox publication |
| `core/tasks.py:dispatch_upload_job` | Sets task ID; routes over 20 MiB to existing large task | Separate compatibility lookup ID, delivery IDs, attempt identity and scheduler claim |
| `core/tasks.py:claimed_upload` | Atomic pending claim gated by task ID | Generation/attempt/resource validation and explicit recovery |
| `core/telegram_utils.py` | Bot membership/cooldown cache and broad fallback; host file lock for user session | Typed outcomes, shared reservations and owner routing; no fallback on unknown send |
| `core/telegram_utils.py:upload_file_to_telegram` | `requests.post(files=...)` | Inspect/replace multipart buffering with bounded streaming encoder |
| `sdk/python/telestore/client.py` | Streaming multipart encoder; seekable file handling; pending polling | Add optional idempotency and phase/review handling, keep existing sources/contracts |
| `frontend/src/pages/UploadedFilesPage.tsx` | Browser transfer plus polling and retries | Backend phases, persisted job references, safe resume/check/retry actions |

The current SDK seeks inputs. A truly one-pass generator stream is not an existing
compatibility promise that this work must silently invent. Current upload acceptance
limit is 2 GiB and bot routing is 20 MiB; retain them until transport qualification.

## 4. Invariants and practical limits

- One accepted logical operation has one owner and at most one finalized StoredFile.
- Many broker deliveries may refer to that operation; they do not permit many sends.
- No network calls occur while holding database row locks.
- A worker must hold valid attempt ownership and required reservations before send.
- Worker crash, publish timeout and socket timeout are not proofs of non-delivery.
- Success and result linkage are committed together after provider verification.
- Cleanup never changes successful upload state into failed upload state.
- Staging and worker scratch are private; raw locations are never exposed to users.
- Byte limits, slot limits, memory limits and bandwidth limits have distinct units.
- PostgreSQL is required for distributed operation. SQLite remains a single-process
  development/test profile and is not evidence of distributed correctness.
- No promise of exactly-once Telegram side effects. Telegram and PostgreSQL do not
  share a transaction; unresolved ambiguity stops automatic resend.
- Scheduling cannot guarantee finite waits during a provider outage or continuous
  overload. Admission limits and explicit overload responses are required.

## 5. Component architecture

```mermaid
flowchart LR
    Client[Browser or SDK] --> Web[Django admission and receipt]
    Web --> Stage[Private S3 or filesystem staging]
    Web --> DB[(PostgreSQL jobs and outbox)]
    Scheduler[Fair scheduler] --> DB
    Publisher[Outbox publisher] --> DB
    Publisher --> Broker[Redis and Celery]
    Broker --> Worker[Eligible transfer worker]
    Worker --> Stage
    Worker --> DB
    Worker --> Bot[Bot HTTP transport]
    Worker --> Owner[Dedicated user session owner]
    Bot --> TG[Telegram]
    Owner --> TG
    Recovery[Reconciler and cleanup] --> DB
    Recovery --> Stage
    Recovery --> Owner
    Web --> Progress[Redis optional progress cache]
```

Keep the Django application a modular service. Proposed modules are
`core/uploads/{state,staging,dispatch,scheduling,leases,integrity,reconciliation,telemetry}.py`
and a session-owner service/management command. Extract only responsibilities this
work actually uses. Existing task functions delegate to these services; do not
perform a general rewrite of all Telegram/backup code.

## 6. Data model and constraints

Names are proposed; align with existing model conventions during implementation.

| Record | Required fields and constraints |
| --- | --- |
| UploadJob extension | UUID operation ID unique; existing numeric ID; owner/key/channel; phase; monotonically increasing state_version; current attempt; storage receipt; next eligible time; safe reason code; timestamps; verification evidence; result link |
| UploadAttempt | Job, increasing attempt number unique per job, UUID identity, generation, transport/bot/session/worker, send-intent timestamp, provider receipt, typed outcome, retry eligibility, started/finished times |
| StagedObject | UUID/key, backend configuration alias, backend kind, optional version ID, expected/actual size, server SHA-256, receiving/ready/quarantined/cleanup_pending/deleted, storage domain, acceptance/cleanup evidence |
| DispatchOutbox | Unique job/attempt/event identity, payload of IDs, due time, publish claim expiry, publication state, delivery ID, attempts and redacted error |
| ResourceSlot | Resource type/ID/slot number unique; capacity state, quarantine reason; generation |
| ResourceLease | Slot, attempt, owner incarnation, generation/token, expiry, released state; at most one current lease per slot |
| WorkerRegistration | Stable host identity plus process incarnation; queues, storage domains, capabilities, configured/measured capacity, health and drain state |
| BotChannelHealth | Unique bot/channel, membership verification/expiry, cooldown-until, error category; bot-global authentication health separately |
| SchedulingAccount | User/service class, weight, accumulated credit, queue sequence, active slots/bytes, bounded aging reservation |
| UploadEvent | Job/attempt, event code, actor/service identity, safe details, timestamp; transitions and review actions only |
| SessionOwnerOperation | Unique operation ID, session alias, owner generation, durable intent/receipt/outcome; allow response replay without a new send |

Use explicit constraints on unique operation, attempt numbering, delivery alias,
slot ownership and final result. Store old task IDs in a lookup/alias record so
existing status URLs continue resolving the logical job after retries.

Persist only immutable, necessary provider evidence. Do not overwrite late receipts
from old attempts: record them as evidence for the reconciler, without permitting
the stale attempt to finalize a newer generation. Scope idempotency to authenticated
principal/API credential and endpoint; never deduplicate files across owners by hash.

Index jobs by `(phase, next_eligible_at, id)`, attempts by job/time, leases by expiry,
outbox by due/state, health by bot/channel, and events by job/time. Enforce bounded
pagination and plan operational retention for events independently of file bytes.

Protect referenced attempts, accepted sources, provider receipts and review evidence
from accidental cascading deletion. API-key deletion must not erase the immutable
credential identity used to scope an existing operation. Explicit account-deletion
policy is separate; do not broaden unrelated soft-delete behavior in this migration.

## 7. State and status contract

| Phase | Display text | Legacy status | Meaning/action |
| --- | --- | --- | --- |
| receiving | Receiving file | pending | Receipt exists; not yet accepted for background delivery |
| validating | Checking file | pending | Check actual size and server-side digest |
| queued | Waiting for upload slot | pending | Accepted and durable; includes capacity reason |
| transferring | Sending to Telegram | processing | Send intent recorded and operation underway |
| confirming | Confirming storage | processing | Provider receipt is being verified/finalized |
| reconciling | Checking upload outcome | processing | Delivery uncertain; no owner retry |
| retry_wait | Waiting to retry | pending | Confirmed retryable failure; next time recorded |
| review_required | Review required | failed | Automatic processing stopped; retry_allowed=false |
| failed | Upload needs attention | failed | Known failure; retry_allowed depends on evidence |
| completed | Stored successfully | success | Verified Telegram receipt and committed result |

`failed` as a compatibility status does not grant retry permission. Retry checks
phase and evidence on the server. Reason codes distinguish `user_limit`,
`worker_capacity`, `bot_cooldown`, `staging_unavailable`, `integrity_mismatch`,
`provider_outcome_unknown`, `dispatch_delayed`, and `review_required`.

Browser receiving progress is local until a receipt/job exists; do not pretend it
was polled from the server. After acceptance, polling returns actual persisted
phases. Backend workers, not GET endpoints, make transitions.

```mermaid
stateDiagram-v2
    [*] --> receiving
    receiving --> validating
    validating --> queued
    validating --> failed
    queued --> transferring
    transferring --> confirming
    transferring --> reconciling
    transferring --> retry_wait
    confirming --> completed
    confirming --> reconciling
    reconciling --> confirming
    reconciling --> review_required
    reconciling --> retry_wait: definite non-delivery
    retry_wait --> queued
    failed --> queued: safe owner retry
    review_required --> confirming: verified existing message
    review_required --> queued: explicit reviewed resend
    completed --> [*]
```

## 8. Admission, staging and cleanup

### 8.1 Receiving a file

Authenticate, authorize destination, check feature policy, quota, known size and
idempotency before accepting bulk work where Django/proxy integration permits.
Do not assume reading `request.FILES` avoids Django's prior multipart buffering.
Implement and test an upload-handler/body path that incrementally writes the
selected backend. Enforce an actual byte counter even with missing or false
Content-Length; unknown sizes reserve/grow bounded capacity or require a size.

Create a receiving register before final backend completion so crashes are
reconcilable. Write a unique immutable key; never use user filenames as paths.
The request is accepted with 202 only after the object is complete, actual size and
server digest recorded, and job/outbox transaction committed. An object completed
before DB commit is an orphan candidate to investigate, not silently lost bytes.

### 8.2 S3-compatible backend

Use a maintained S3 client with bounded transfer settings. Incremental multipart
storage avoids building the whole object in RAM. Complete and stat the object before
marking ready. Record backend alias/key/version; keep credential material in secrets.
Do not equate multipart ETag with SHA-256. Qualify checksum, versioning and error
semantics against the chosen S3-compatible implementation.

Create separate namespaces for incomplete/unaccepted receipts and accepted content.
Incomplete multipart upload lifecycle cleanup is allowed. Accepted, unresolved
objects must have no age-only lifecycle deletion. Object version cleanup must also
respect retained attempts and evidence; no public access or client-visible S3 URLs.

### 8.3 Filesystem backend and outage fallback

With no S3 configuration, choose filesystem explicitly and validate free disk and
access permissions. Write a partial file, flush and fsync, then atomically rename
within that filesystem before marking ready. Qualify shared-filesystem semantics.
Record a storage-domain identifier that eligible workers must share.

With S3 configured but unavailable, fallback is off by default. When enabled,
fallback requires a configured domain and at least one capable worker. If S3 failed
mid-receipt, do not assume consumed request bytes can be replayed. Restart from a
complete retained local copy if one exists; otherwise fail reception clearly.
Never silently stage half a file on S3 and half on disk as one accepted object.

### 8.4 Worker materialization

First implementation materializes S3 content to a bounded private scratch file when
the existing Telegram transport needs a path. Verify size and SHA-256 before send;
this avoids discovering corruption after sending the entire object. Reserve scratch
disk separately from active-byte credits. S3 adds a worker download and local disk
requirement in this mode; document and measure it. Later streaming optimizations
must preserve integrity and recovery guarantees.

### 8.5 Cleanup rules

Automatic deletion of the authoritative accepted staging object requires all of:
provider identity recorded, independent message verification recorded, matching
owner/channel/size metadata, and committed job/result transaction. Cleanup uses an
idempotent outbox action; failures produce cleanup backlog, never upload failure.

Delete by immutable backend/key/version and confirm deletion before releasing its
staging quota. An ambiguous delete response retries that same identity; it must not
delete a newer replacement source. A missing object after confirmed success permits
cleanup accounting to finish; a missing unresolved source is a recovery incident.

Where permissions cannot verify the message, retain bytes and enter reconciliation
or review. A Telegram send acknowledgement plus metadata is not a byte-for-byte
round-trip checksum proof. Full download-and-hash remains a separate optional drill.

Incomplete, never-accepted receipts may expire after 24 hours after proving no live
receipt/attempt claims them. Accepted failed/review bytes have no automatic expiry
in this release. Alert on age/capacity; a future explicit authorized discard policy
must not be disguised as generic cleanup. Scratch copies may be removed once a
verified durable source remains and no live transfer references them.

## 9. Reliable dispatch and duplicate prevention

1. Save accepted job plus unique dispatch intent together in PostgreSQL.
2. Publisher claims due outbox rows briefly, releases locks, publishes IDs to Celery,
   then records acknowledgement. Crash after publication may publish twice.
3. Consumer validates job/attempt generation and acquires all execution permissions
   in a short transaction. Duplicate consumers exit without sending.
4. Record send intent before the external call. This leaves an unavoidable uncertain
   interval if the worker crashes immediately before or after sending.
5. Save provider receipt promptly. Verify it, then atomically finalize job/StoredFile.
6. Schedule cleanup independently after commit. Replication consumes only finalized
   files and preserves existing RAIC protections.

Preallocate a compatibility task lookup ID for 202 responses even if the outbox has
not yet reached Redis. It identifies work, not proof that a worker received it.
Remove broad inline resend fallbacks after publish failure: the publish may have
succeeded despite a missing response. Recovery uses the existing operation.

Idempotency-Key is optional for legacy clients and generated by updated SDK/UI per
logical upload. Repeating it returns the same job/result; conflicting metadata
returns 409. Without a client digest, matching metadata does not prove identical
bytes, so never replace accepted content based only on a repeated key. Keep mapping
for the job's lifetime. Proxy/body handling may still receive bytes before dedupe;
document this limitation. Explicit new upload action generates a new key.

## 10. Retry, reconciliation and review

Typed transport outcomes are mandatory: confirmed success, confirmed failure,
permission failure, rate limit, and unknown. Generic socket failures after request
transmission are unknown; HTTP 5xx is not automatically proof of no side effect.
Permission/authentication failures do not loop across every bot. Channel-specific
failures update channel health; invalid credentials disable the affected bot.

Three automatic resend retries after the first confirmed retryable failure. Delays
are 5, 15 and 45 seconds plus 0-20 percent jitter. Store next_eligible_at; no sleeping
worker. Provider retry-after is a minimum, even if it exceeds local delay limits.
After 15 minutes of ordinary automatic retry eligibility, stop automatic attempts;
a longer provider instruction must never be shortened and remains visible for
later explicit retry. Publish retries and reconciliation probes are separate counts.

Reconciliation probes start at 10, 30, 60, 120 and 300 seconds; enter review after a
configurable 15-minute investigation window without proof. Query recorded message
IDs through an authorized session owner, or use persisted provider operation receipt.
An opaque operation marker may be placed in a Telegram caption only after integration
tests validate recording/search permissions and no sensitive metadata disclosure.
Bound channel-history lookup by time/channel/marker. Hosted Bot API is not assumed
to provide arbitrary searchable channel history. No match is not proof of absence.

Review commands must support dry-run inspection, attach verified message, retry
verification, and explicitly authorize resend with duplicate-risk acknowledgement.
Require staff authority, reason, current state_version and full audit. Do not expose
bot credentials or broad channel browsing to owners. Owners see review status and
their own safe error details. Review UI belongs to item 12; commands ship here.

If several matching messages exist, record duplicates for review; never silently
delete potentially referenced content. Known-safe extra copies can later be removed
under explicit ownership/reference checks and existing retention rules.

## 11. Scheduling algorithm and resource policy

### 11.1 Selection and accounting

Use hierarchical weighted deficit round robin: first service class (interactive or
background), then user/account. Deficit means saved scheduling credit. Every active
account gains quantum times weight; debit max(file size, minimum cost) when a job
starts. Reset credit for inactive empty queues. Retain a cap sufficient for the
largest accepted job; skip ahead mathematically through empty-credit rounds.

This schedules whole operations, not network packets. It provides approximate
start fairness; no exact bandwidth or completion-time fairness is promised. Use
expected bytes for downloads and copy size for RAIC as a conservative cost signal,
while retaining operation-specific slot limits because server-side copy cost differs.

Within a user queue, prefer FIFO among eligible jobs. Temporarily bypass jobs with
unavailable permissions/storage and expose their reason. An eligible job waiting
over 120 seconds may receive one bounded aging reservation per resource pool.
Stop admitting conflicting smaller work until sufficient capacity drains. Recheck
eligibility each pass; expire that scheduling hold after 120 seconds and reconsider.
Oversized-to-budget jobs fail admission/configuration, not wait forever.

Credit, active-byte counters and slot claims are authoritative in PostgreSQL. Use
one elected scheduling leader per pool for ordering, with database-guarded claims
that remain safe under leadership overlap. Poll due work in bounded batches; wakeups
are hints. Partition pools only when fairness/account ownership across pools is
explicit; do not create unlimited uncoordinated schedulers claiming global fairness.

### 11.2 Admission and reservation

Reserve capacity in a fixed lock order: global/pool, account, channel, bot/session,
worker. Acquire all needed rows and counters together, or release all. Never hold
database locks across Telegram or S3 calls. A dispatch reservation gets 30 seconds
for an eligible worker to claim it; durable recorded ownership resolves late delivery.
Unclaimed work is reconsidered without spending service credit twice.

Worker destinations use registered capability queues, not arbitrary Celery delivery.
Each registration includes storage domains, process incarnation and transport support.
A direct HTTP executor participates in the same admission policy and counts against
deployment capacity. It cannot bypass fairness simply because its caller waits.

Initial test profile: 4 total transfers, 2 per worker, 1 per bot, 2 per channel, 2 per
user; 4 GiB active per user and 8 GiB globally with current 2 GiB acceptance maximum.
Staging limit starts at 20 GiB only for a development example; actual deployment
requires explicit capacity sizing. Avoid admission above physical free-space safety
margin, irrespective of configured quotas. Initial quantum 16 MiB, minimum job cost
1 MiB, equal user weights. Interactive/background weights 4:1, background maximum
one active transfer and a protected scheduling opportunity so it cannot starve.
These are policy values, not provider limits. Channel/bot cooldown rules override them.

### 11.3 Leases, heartbeats and stale processes

Running reservation TTL 90 seconds; worker heartbeat/lease renewal 20 seconds.
Renew bounded batches only for attempts actually tracked by that worker. Database
time is authoritative for lease comparisons; local monotonic time manages elapsed
I/O deadlines. A missing heartbeat signals suspicion, not confirmed death.

On expiry, fence state mutation by increasing generation. Before-send claims can
be released after transactionally proving no send intent. Sending claims enter
reconciliation and affected capacity is quarantined. A stale process may return a
receipt as append-only evidence but cannot commit new job state.

TTL is not cancellation. If the transport owner still runs, obtain operation state
or stop/drain it and confirm termination before reclaiming protected capacity.
If termination cannot be established, use bounded investigation followed by staff
review; do not automatically remove quarantine because a timer elapsed. Releasing
bot capacity for unrelated operations and authorizing resend of the old job are
separate audited decisions. Reduce advertised capacity while uncertainty remains.

### 11.4 Health and bandwidth

Rate limits set next permitted time; permissions invalidate bot/channel membership;
invalid tokens disable the bot globally. Retry alternate bots only for confirmed
non-delivery, never after ambiguous transmission. Store shared health in PostgreSQL;
cache reads in Redis without making Redis the only copy of a cooldown.

Use optional token buckets for actual byte pacing where transfer readers/writers
can enforce it; count real bytes and bursts. A local limiter alone does not enforce
a global multi-host limit. Global pacing requires shared grants and bounded local
allowances, with conservative behavior if grant service is unavailable. Memory and
disk I/O remain separately constrained at process/container level.

## 12. Hybrid response and transport routing

| Caller/mode | Response policy |
| --- | --- |
| Dashboard | Stage; return 202; poll to final state |
| API explicit async | Stage; return 202 regardless of file size |
| Legacy API default within current small threshold | Preserve final 200 success behavior; execute under shared job/lease rules with retained spool |
| Legacy API default above current threshold | Preserve current 202 behavior |
| New explicit bounded-wait mode | Stage, run background job; return final result if ready within requested bounded wait, otherwise 202 |
| Optional small direct mode | Off by default; explicit request and configured ceiling; foreground transfer with no promise of durable retry |

Use `Prefer: wait=N` for new bounded wait, capped at 15 seconds initially; measure
the wait after receipt, never claim it caps the client's byte-upload duration. With
respond-async also present, async wins. Keep existing query async opt-in.

Expose the optional direct exception through `?mode=direct`. Reject its combination
with explicit async as 400 rather than silently weakening requested durability. An
oversized direct request is also a clear validation error; callers can deliberately
choose the staged path. This differs from two compatible Prefer headers, where
respond-async wins over bounded waiting.

Staging/response route and transport selection are independent. Keep hosted bot
threshold 20 MiB until read-path and capability qualification permits change. Use
the existing user transport above threshold or safe authorized fallback. The Local
Bot API gateway is a different future component from the Telethon session owner.

Optional direct ceiling is 5 MiB initially, never 1-2 GiB by default. Direct means
no durable staging guarantee, not zero buffering or zero disk. Record its intent and
outcome; unknown delivery still enters review even if bytes are no longer available.
If staging is unavailable, do not silently switch async callers to this mode.
This optional exception does not weaken cleanup for already accepted staged jobs.

Preserving the legacy small final-response contract means preserving potentially
long foreground requests for that legacy mode. Recommend async to new integrations;
do not silently change legacy callers to 202 under load. If no foreground capacity
is available within an admission window, return a clear overload response without
sending. Do not issue both an error and a secretly active new transfer.

## 13. API, SDK and frontend contracts

Keep all existing endpoint paths. Add a canonical job endpoint
`GET /files/upload/jobs/<upload_id>/` and bounded owner-filtered batch status
`POST /files/upload/jobs/status/` (read-only application behavior). Existing
`GET /files/upload/status/<task_id>/` resolves historical task aliases to that job.
Keep retry endpoint; require failed-and-safe evidence and current policy.

Proposed HTTP semantics:

| HTTP response | Meaning |
| --- | --- |
| 200 | Completed upload metadata, or successful status read |
| 202 | Complete source accepted durably; processing may still await dispatch |
| 400 / 413 | Invalid request or actual file exceeds supported size |
| 401 / 403 | Authentication/authorization or feature-policy rejection |
| 409 | Idempotency conflict, unsafe retry, or stale review/source version |
| 429 | User admission/quota limit with safe retry advice |
| 503 | Global capacity/storage unavailable before durable acceptance |

On a lost HTTP response, clients recover through the idempotency key or job ID;
they cannot infer rejection from a socket error. Add owner-authenticated lookup
`GET /files/upload/operations/<operation_key>/` with opaque validated keys and
redacted URL logging. A 202 is never returned for a partial source. Once durable
acceptance committed, Redis failure is queued-with-reason, not an upload rejection.

Example additive status payload:

```json
{
  "upload_id": 123,
  "task_id": "compatibility-lookup-id",
  "status": "processing",
  "phase": "reconciling",
  "state_version": 7,
  "reason_code": "provider_outcome_unknown",
  "message": "Checking whether Telegram stored this file.",
  "retry_allowed": false,
  "requires_review": false,
  "progress": {"bytes_sent": null, "total_bytes": 2202009, "updated_at": null},
  "next_poll_after_seconds": 5
}
```

Never expose filesystem paths, bucket credentials, raw Telegram URLs/tokens or
other owners' jobs. Recheck user/API-key ownership, revocation and CSRF where
appropriate. Stop new sends when account/key authority has been revoked; recover
already-issued side effects internally without exposing them to unauthorized callers.

SDK: preserve upload/wait/async/retry return shapes. Add optional idempotency key,
job lookup, and safe handling of retry_allowed/requires_review. Exceptions preserve
upload/task IDs and reason codes. Network polling errors use bounded retry; timeout
means stopped waiting, not cancellation or resend. Respect server polling advice
within configured client bounds. No client hashing or new one-pass-stream promise.

Frontend: retain operation key/job ID so reload can resume status without uploading
again. Backend list of owned unfinished jobs supports recovery if browser storage is
lost. Display backend phases, timestamp freshness, review state and explicit allowed
actions. Stop automatic polling after terminal review/failure; offer check again.
Aborting the browser wait does not cancel server work. Existing stop/dismiss wording
must reflect that. Update local file list only on verified committed success.

Replacement bytes: offer explicit replace-source operation only for confirmed
unusable staging and no active/unknown send. Authorize against the same job, increment
source version, verify new server size/digest, preserve old evidence. Do not claim it
matches the user's original file without a prior trustworthy digest. No browser
resumable chunk protocol is introduced; whole-file reselection may be necessary.

## 14. Integrity, telemetry, polling and memory

Calculate server SHA-256 incrementally during receipt. Verify staged bytes before
Telegram submission and retain digest with file metadata. Integrity evidence levels:
received-byte fingerprint, staged-copy verification, provider message verification,
and optional full round-trip verification. Never label the third as the fourth.

Durable transitions go to PostgreSQL once per transition, using version checks.
Bytes/estimated speed go to Redis at most every 2 seconds per active job. Worker
heartbeats renew active leases in batches; they are not database writes per browser
poll. GET status reads never update progress. State cache is optional and bounded;
security decisions and success verification remain authoritative. Polling suggestions
2 seconds transferring, 5 queued, 10 reconciling, with jitter and hidden-tab backoff.

Measure receive, validation, queue, transfer, verification, DB finalize and cleanup
durations; attempts/reasons, active slots/bytes, staged occupancy and oldest age,
quarantined capacity, bot permission/rate failures, dispatch age, memory RSS, scratch
disk and throughput. Metric labels use bounded categories, not filenames/job IDs.
Put identifiers in redacted structured logs. Progress may move backward on a new
attempt; display attempt change rather than forcing misleading monotonic totals.

Bound stream buffers, multipart encoder buffers, S3 part count/concurrency, session
owner queues, broker prefetch, event batches and download producer queues. Example
worker scratch/stream chunk 1 MiB and S3 part size 8 MiB are test defaults; enforce
backend minimums and maximum part counts. Limit file descriptors/connections too.
Do not call `read()` without a bound for an upload, or put raw bytes in Celery.
SDK already uses MultipartEncoder; audit changes for regressions and verify caller
stream position/resource closure. Memory acceptance is measured RSS versus configured
budget at maximum concurrency, not an assumption from file size alone.

## 15. Multiple hosts and session ownership

Single host: Django, workers, scheduler and session owner may run as separate
processes with one private filesystem domain. Redis/PostgreSQL may be local or
remote. Docker volumes must be explicitly mounted. Multiple hosts: stateless web
instances, shared PostgreSQL, Redis, S3 staging, capability-routed workers and one
owner process per configured Telegram user session.

Owner API is private and service-authenticated (TLS/mTLS or equivalent deployment
credentials). Accept operation IDs and allowlisted storage/channel references,
never arbitrary paths or Telegram commands. Each owner keeps its own session on an
exclusive persistent disk, bounded operation queue and durable operation receipts.
Web/ordinary workers do not open that session database. Route upload, download,
verification, delete, channel operations and RAIC user-client calls through the
owner where they share the session. This closes bypasses beyond upload code.

Start at one concurrent operation per session for compatibility; increase only after
Telethon concurrency, cancellation and memory qualification. Multiple independently
authorized sessions may run on different owners. Choose a healthy session with
destination membership and capacity; record the choice. Two users' files can run
in parallel on different eligible sessions; a single available session remains a
bottleneck. Do not assume every session can access every channel.

Transfer worker -> owner handoff carries object references; only the process actually
performing provider transfer consumes its transfer slot/scratch budget. Bound any
client waiting on owner response; use operation submit/status for uploads. Downloads
need a separately bounded streaming internal response and disconnect handling.

Owner host failover must not open the same session concurrently on another host.
Use manual confirmed shutdown/old-host fencing for initial relocation, or a genuinely
independent session. A distributed lease alone cannot stop the old process from
talking to Telegram. Document session backup, auth bootstrap, draining, operation
receipt recovery and restoration permissions. Automated unsafe session-file failover
is not a release feature.

## 16. Failure behavior and release gates

| Injected failure | Required outcome |
| --- | --- |
| Duplicate HTTP idempotency key | One logical upload; no accepted-source overwrite |
| Duplicate/out-of-order Celery delivery | Only current eligible attempt can send |
| DB saved; Redis down | Accepted staged job remains queued with due outbox |
| Publish succeeds; acknowledgement lost | Redelivery/publish duplicate is harmless to send claim |
| Worker dies before send intent | Safe requeue after ownership checks |
| Worker dies just after send intent | Reconcile; absence of evidence is not safe retry |
| Telegram accepted; response lost | Retain source; search/receipt verification or review |
| DB finalization fails | Retain source; attach verified receipt and finalize later |
| Cleanup fails | Successful job plus cleanup backlog; no resend |
| Corrupt staged/scratch bytes | Block send, quarantine, safe replacement path |
| Two schedulers claim a slot/user budget | Constraint/transaction allows only permitted capacity |
| Old worker returns after expiry | Cannot finalize; receipt is preserved for review |
| Bot auth revoked / channel permission lost | Correct global/channel health update; safe fallback only |
| Provider rate limit | Respect minimum retry time without sleeping transfer worker |
| S3 down with no reachable disk fallback | No fake acceptance; actionable receive error |
| Source host lost | Shared object recovered by eligible host; host-only source explicitly unavailable |
| Redis progress cache lost | Durable job state survives; UI displays unknown progress |
| Burst of small jobs with large job waiting | Aging/capacity draining admits eligible large job under finite healthy load |
| Continuous interactive work | Background receives configured minimum opportunity |
| Account/key disabled during queue wait | No new unauthorized send; safe reconciliation of earlier side effects |
| Session owner partitioned | No automatic second opener of same session |

Additional checks: malformed metadata, zero-byte file, exact threshold boundaries,
maximum file, oversized body, MIME/filename preservation, expired sharing, cross-owner
status/retry/replacement attempts, SDK wait timeout, polling rate limits, worker
shutdown/drain, storage quota races and RAIC/deletion races around finalized files.

Proposed operator commands (names are new, not claims of existing executables):

- `inspect_upload <id>`: redacted state, source readiness, attempts, claims and receipts.
- `reconcile_uploads --dry-run`: default inspection; `--apply` performs safe checks.
- `review_upload <id> --attach-message ... --expected-version N --reason ...`:
  verify exact destination/message and attach evidence; no raw database editing.
- `review_upload <id> --authorize-resend --acknowledge-duplicate-risk
  --expected-version N --reason ...`: explicit audited exceptional resend decision.
- `inspect_upload_capacity`: workers, leases, quarantines, queue age and policy revision.
- `drain_upload_worker <incarnation>`: stop new claims, then wait for active work.
- `cleanup_upload_staging --dry-run`: report eligible cleanup; `--apply` obeys invariants.

Restrict these commands through deployment access controls and explicit actor
attribution. They do not grant anonymous HTTP access or bypass file-retention policy.

## 17. Configuration specification

Use existing feature registry and env parsing conventions. Names below are proposed
new settings and must be documented in root `.env.example`, SDK/frontend examples
where relevant, feature flags reference and both READMEs. Do not edit real secrets.

| Group | Proposed settings / initial defaults |
| --- | --- |
| Staging | `UPLOAD_STAGING_BACKEND=filesystem`; existing `UPLOAD_STAGING_DIR`; `UPLOAD_STAGING_DOMAIN=local`; `UPLOAD_STAGING_DISK_FALLBACK=false` |
| Object storage | `UPLOAD_STAGING_S3_ENDPOINT`, `...REGION`, `...BUCKET`, `...PREFIX`, `...ACCESS_KEY_ID`, `...SECRET_ACCESS_KEY`, optional session token; prefer workload credentials when available |
| Storage limits | `UPLOAD_STAGING_MAX_BYTES`, `UPLOAD_SCRATCH_MAX_BYTES`, `UPLOAD_DISK_MIN_FREE_BYTES`; require deployment sizing |
| Receipt cleanup | `UPLOAD_INCOMPLETE_RECEIPT_TTL_SECONDS=86400`; no accepted-failure TTL |
| Routing | `UPLOAD_DIRECT_ENABLED=false`, `UPLOAD_DIRECT_MAX_BYTES=5242880`, `UPLOAD_WAIT_MAX_SECONDS=15`; retain existing bot/max-file thresholds |
| Slots | `UPLOAD_GLOBAL_CONCURRENCY=4`, `UPLOAD_WORKER_CONCURRENCY=2`, `UPLOAD_BOT_CONCURRENCY=1`, `UPLOAD_CHANNEL_CONCURRENCY=2`, `UPLOAD_USER_CONCURRENCY=2` |
| Bytes | `UPLOAD_USER_ACTIVE_BYTES=4294967296`, `UPLOAD_GLOBAL_ACTIVE_BYTES=8589934592` |
| Backlog | `UPLOAD_USER_PENDING_LIMIT=100`, `UPLOAD_GLOBAL_PENDING_LIMIT=10000`; count accepted queued/retry jobs, also enforce retained-source quota |
| Fairness | `UPLOAD_FAIR_QUANTUM_BYTES=16777216`, `UPLOAD_MIN_COST_BYTES=1048576`, `UPLOAD_AGING_SECONDS=120`, `UPLOAD_AGING_HOLD_SECONDS=120`; weights 4:1 interactive/background |
| Leases | `UPLOAD_DISPATCH_LEASE_SECONDS=30`, `UPLOAD_LEASE_SECONDS=90`, `UPLOAD_HEARTBEAT_SECONDS=20` |
| Retry | `UPLOAD_RETRY_DELAYS_SECONDS=5,15,45`, `UPLOAD_RETRY_JITTER_RATIO=0.2`, `UPLOAD_RETRY_WINDOW_SECONDS=900` |
| Reconciliation | `UPLOAD_RECONCILE_DELAYS_SECONDS=10,30,60,120,300`, `UPLOAD_REVIEW_AFTER_SECONDS=900` |
| Progress | `UPLOAD_PROGRESS_INTERVAL_SECONDS=2`; configurable polling bounds and cache freshness |
| Sessions | Owner endpoint/identity/secret references, session alias mapping, concurrency and explicit membership registration |
| Optional pacing | Per-user/global byte-per-second and burst allowances; disabled unless actual enforcement implemented |

Validate positive sizes, heartbeat < lease TTL with adequate margin, current maximum
file <= effective hard byte limits, storage backend availability and capability
matching. Booleans cannot disable authorization, fencing, verification requirements
or safe cleanup. Runtime policy revision is recorded with attempts; reducing limits
drains existing work. Revocation/critical health restrictions act immediately on new
starts. No per-company/region policy administration until item 12 adds trusted scope.

## 18. Implementation sequence and commits

Each step updates tests/docs with behavior, commits only scoped files, and reports
before/after results. The plan is for review before runtime implementation begins.

| Step | Work | Exit evidence / suggested commit subject |
| --- | --- | --- |
| 0 | Capture test baseline, route/SDK fixtures, environment inventory without secrets | Existing failures recorded; `Document upload compatibility baseline` |
| 1 | Additive job/attempt/staging/outbox/alias/event migrations and state service | Unique constraints and stale-update tests; `Introduce upload operation register` |
| 2 | Filesystem/S3 receipt interfaces, quota reservations, digest/scratch verification and cleanup | Fault-injected receipt tests; `Add durable staging backends` |
| 3 | Outbox publisher and shared task executor preserving public task contract | Publish/crash/duplicate tests; `Make upload dispatch recoverable` |
| 4 | Typed transport outcomes, provider receipts, verified finalization | No unknown-error fallback; `Guard Telegram upload finalization` |
| 5 | Reconciler, retry classification, review/inspection commands | Crash-window and admin authorization tests; `Add upload outcome recovery` |
| 6 | Shared bot/channel health, worker registry, all-or-none resource leases | PostgreSQL concurrent claims; `Coordinate transfer capacity across workers` |
| 7 | Full weighted fairness, aging, bytes, RAIC allocation and optional pacing | Scheduler simulation and load tests; `Implement fair upload scheduling` |
| 8 | Response-policy service, legacy inline guarded executor and opt-in direct route | Exact API matrix tests; `Preserve upload compatibility with shared scheduling` |
| 9 | Backend phases/progress, batch status, SDK idempotency/review, frontend recovery | SDK/UI behavior and request-memory checks; `Expose reliable upload progress` |
| 10 | Dedicated session owner with private operation protocol; route all shared-session consumers | Duplicate operation, owner death, stream and access tests; `Isolate Telegram session ownership` |
| 11 | Single/multi-host Compose or deployment examples, draining, secrets, health and environment docs | Real multi-container process failure drill; `Document distributed upload deployment` |
| 12 | Full regression, benchmark/failure report, final docs and release checklist | All gates met or explicit release blockers; `Record upload delivery verification` |

Dependency order: state/register first; storage and dispatch before autonomous
recovery; leases before fair allocation; compatibility/UI before rollout; full
multi-host activation only after shared storage and exclusive session ownership.

## 19. Migration, deployment and rollback

Add fields/tables with safe defaults. Backfill existing jobs with filesystem receipt
references without reading live contents unnecessarily. Existing success records
remain success; absent verification evidence must not be fabricated. Existing
processing jobs at cutover become recovery candidates, not silently fresh attempts.
Keep historical task IDs as aliases and retain compatibility wrappers.

Do not run old unguarded workers alongside new scheduling semantics. Stop new
admissions, drain or classify active attempts, stop old workers, migrate, deploy
compatible web/workers/owner together, then reopen admissions. Scheduler/outbox
can start paused while schema verification runs. Provide dry-run migration report.

Rollback pauses admissions/publication, drains or quarantines active work, and
reverts only to a build that understands persisted attempts. Do not drop audit,
outbox or storage records, resend uncertain operations, or downgrade schema beneath
active jobs. A forward fix may be safer than old worker rollback.

Single-machine and distributed examples must specify actual shared mounts, PostgreSQL,
Redis persistence/eviction policy, proxy/body limits, timeouts, private service
networks, worker scratch capacity and restart supervision. No assumption that a cloud
provider automatically mounts another service's disk. Credential rotation remains a
prerequisite before controlled live Telegram/S3 drills.

## 20. Verification, acceptance and handover

Use isolated SQLite unit tests plus PostgreSQL integration tests for concurrency;
temporary filesystem/S3-compatible test storage; fake Telegram by default. Real
provider drills use explicitly configured disposable data/channels, never arbitrary
user files. Redis outage/process-kill tests require a controlled local stack.

Run backend check, pytest including SDK, frontend type-check/lint/build and targeted
browser checks for phases/review/reload. Benchmark 100 KiB, 5 MiB, 20 MiB and large
files up to the accepted maximum, with mixed users and failure injection. Record
p50/p95 queue/total latency, peak RSS/scratch, publication backlog and fairness waits.
No invented speedup or throughput claim. Long tests may use generated streaming
fixtures rather than storing all bytes in memory.

Acceptance requires every row in the failure matrix, permission boundaries, bounded
memory at configured concurrency, compatibility fixtures and a documented operational
recovery walkthrough. Outstanding live provider validation blocks a production-ready
claim even if mocks pass. Item 12 alert delivery may still be separate, but the
release report must state that monitoring gap prominently.

- [ ] Report migrations and every new environment setting.
- [ ] Update server/SDK READMEs, env examples, system design and learning guide.
- [ ] Itemize items 2, 4, 5, 6 and 7 as implemented, verified, or blocked with evidence.
- [ ] Carry forward item 1 gateway, item 3 resumable receipt, item 11 secrets, item 12 monitoring, and client-checksum deferral.
- [ ] Remind the user at the end of implementation to convert both this plan and the scheduling guide to PDF; keep current work Markdown-only.

## 21. Primary references

Research informs this proposal; it does not prove the implementation works. Verify
library settings against the repository's pinned versions when coding.

- [OSTEP: priority and starvation](https://pages.cs.wisc.edu/~remzi/OSTEP/cpu-sched-mlfq.pdf)
- [Deficit round robin: original author's publication summary](https://cseweb.ucsd.edu/~varghese/publications.html)
- [PostgreSQL row locking and SKIP LOCKED](https://www.postgresql.org/docs/current/sql-select.html)
- [Celery task acknowledgement and worker loss](https://docs.celeryq.dev/en/stable/userguide/tasks.html)
- [Celery Redis visibility timeout](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)
- [Redis lease and fencing cautions](https://redis.io/docs/latest/develop/clients/patterns/distributed-locks/)
- [S3 multipart completion and checksums](https://docs.aws.amazon.com/AmazonS3/latest/userguide/mpuoverview.html)
- [Telethon session ownership material](https://docs.telethon.dev/en/stable/concepts/sessions.html)
- [Telegram Bot API methods](https://core.telegram.org/bots/api)
- [Linux resource isolation](https://cdn.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html)
