# Understanding TeleStore scheduling and upload decisions

Date: 2026-09-14
Status: design discussion record. Durable staging, the operation register, outbox,
capacity leases, shared bot health, session fencing, concurrent session transfer
slots, and review escalation are now implemented. Provider-side lookup remains
future work.
Read alongside the
[implementation plan for items 2 and 4-7](../planning/UPLOAD_EXECUTION_PLAN_2_4_7.md).

This guide records the reasoning from our conversation so a future implementation
does not lose the user's choices. It explains terms before using them. The plan
contains precise schemas, endpoints, settings, commits and release checks.

## 1. The problem we are solving

An upload involves several independent participants: the user's device, Django,
temporary storage, a database, a queue, a worker, and Telegram. Each can fail or lose
its connection at a different moment. The design needs to answer four questions:

1. Where are the bytes now?
2. Who is authorized to act on this upload?
3. What do we know happened, as opposed to what we merely suspect?
4. Who should get the next available transfer opportunity?

Fast feedback is useful, but it is not the same as fast completion. We say stored
only after Telegram storage is verified and the database has committed the result.

## 2. What is already present

`UploadJob` is already a database register. It records user, optional API key,
filename, size, MIME type, local staged path, destination channel, task ID, status,
error and final file. Current states are pending, processing, success and failed.
Existing tasks have a guarded initial claim. Failed staged work is retained for
retry; the small synchronous temporary-file helper does not provide that same rule.

Bot selection uses durable bot/channel health plus a cross-worker bot lease. The
user session has a cross-worker database lease and large transfers route to a
dedicated Celery queue. A single owner process holds the Telethon session-file lock
and one authenticated client, then multiplexes a configured small number of sends.
The
implementation does not rename the established
`upload_large_file_task` entry point or break SDK final-result behavior.

### Concurrent user-client transfer deployment

`TELEGRAM_SESSION_TRANSFER_CONCURRENCY` is the maximum number of simultaneous
`send_file` operations for one Telegram user session. It defaults to `2`. It works
for multiple uploads by one user or different users, including different destination
channels; the normal per-user and per-channel limits still apply before a session
slot is claimed.

Run **one** dedicated `telegram-session` worker process per Telethon session file,
with the threads pool and a worker concurrency no larger than this setting:

```text
celery -A TeleStore worker -Q telegram-session -P threads -c 2
```

Starting multiple processes with the same session file is unsafe. A second owner
process needs a separate Telegram user session and its own session alias.

## 3. Decisions that changed as we discussed them

| Question or earlier idea | Decision and reason |
| --- | --- |
| Should every phase update write to the DB? | Important transitions do. Frequent byte counters use throttled Redis progress; polling only reads. |
| Can a job ID replace staging? | No. It identifies work; a worker still needs an accessible copy of the bytes. |
| Is staging server RAM? | Normally disk or object storage. Memory buffering is a separate issue to inspect. |
| Must we use S3? | No S3 configured means filesystem staging. S3 is preferred for workers on different hosts. |
| If S3 fails, silently use any local disk? | No. Enable fallback only with declared storage domain and reachable worker; incomplete receipt may require retry. |
| Could small mean 1-2 GB for a long direct request? | That is not the proposed default. Transport capability does not establish a safe foreground request size. |
| Stage all dashboard uploads? | Yes by default. Optional small direct mode remains explicit and disabled initially. |
| Delete failed staging after a timeout? | No for accepted jobs. Automatic deletion requires verified Telegram storage plus database commit. |
| Does no heartbeat prove failure? | No. It proves lost contact; transfer outcome may remain unknown. |
| Can every error retry another bot? | Only confirmed non-delivery. Uncertain sends must be investigated. |
| Should unresolved outcomes have a review state? | Yes, with staff inspection and explicit actions; no automatic owner resend. |
| Should clients calculate SHA-256 now? | No. Deferred for browser and SDK; no new client hashing in this delivery. |
| Where do alerts and the superadmin dashboard belong? | Item 12, using Telegram notifications plus independent outage monitoring. |
| Will this document become a PDF now? | No. Remind the user at implementation completion and convert later. |

## 4. Uploads, staging and HTTP waiting

An HTTP request is the conversation between a client and Django. Synchronous means
the client waits for the final result in that request. Asynchronous means Django
returns a job reference and the client checks later. Neither says where bytes live.

The normal dashboard sequence is:

```mermaid
sequenceDiagram
    participant U as User device
    participant D as Django
    participant S as Staging
    participant W as Worker
    participant T as Telegram
    U->>D: Send file
    D->>S: Store complete received bytes
    D-->>U: Accepted with job reference
    W->>S: Open and verify bytes
    W->>T: Transfer file
    T-->>W: Message receipt
    W->>T: Verify recorded message
    W->>D: Commit completed file record
    W->>S: Request cleanup after committed success
    U->>D: Check job
    D-->>U: Stored successfully
```

In the implementation the worker commits through PostgreSQL, not an unrestricted
public Django endpoint; the diagram groups application bookkeeping for readability.

A synchronous upload can also use retained staging. That gives us recovery bytes
even though the caller waits. The current API has small synchronous and large
asynchronous behavior; preserve that while adding explicit bounded-wait options.

Direct mode means no durable staging guarantee. It may still use request buffers or
a temporary disk file. Keep it optional for modest files and never select it silently
for a caller who requested background completion. An uncertain direct operation
still needs investigation, even if the user must later supply bytes again.

Staging mainly buys independence and recovery. It can add I/O and does not guarantee
a faster end-to-end upload. Optimize avoidable copies, queue waits and connections
using measurements. Large browser-to-Django uploads still keep their receiving
request open. Direct resumable browser-to-S3 upload can change that later under item 3.

## 5. Filesystem versus S3

A filesystem stores files on a disk mounted into a process's environment. Two
processes on one VPS can share a folder; two containers can have different mounts
even on that same VPS. Two EC2 instances do not automatically share local disks.

Object storage such as S3 gives workers a network-addressable object key. Every
authorized worker can retrieve it, regardless of which web instance received it.
It introduces network traffic, latency and cost. A worker may still need local
scratch disk for a Telegram library that accepts a path.

The register must identify backend, object/path, storage domain, size and readiness.
The worker is selected only if it can read that storage domain. For S3 failures,
fallback is a configuration choice with explicit worker routing. If the first half
of a request was sent to S3 and is no longer locally available, switching the second
half to disk does not produce a complete file.

Accepted unresolved files cannot have an automatic bucket age-deletion rule. We
retain them, alert on capacity, and stop admitting work when safe capacity is gone.
Unfinished never-accepted receipts have a separate cleanup rule. A verified S3 source
can outlive a disposable worker scratch copy; distinguish the two in cleanup logic.

## 6. The phases tell us what the server knows

| Display | Meaning |
| --- | --- |
| Receiving file | Device bytes are arriving; before server registration this is browser-local progress. |
| Checking file | Confirm size and fingerprint of received/staged bytes. |
| Waiting for upload slot | Durable file exists; capacity or eligibility is pending. |
| Sending to Telegram | An authorized attempt is making the provider operation. |
| Confirming storage | Check receipt and commit the file record. |
| Checking upload outcome | A disruption left delivery uncertain. |
| Waiting to retry | A confirmed retryable failure has a future retry time. |
| Review required | Automatic investigation could not establish a safe next action. |
| Stored successfully | Verified provider receipt and committed database result. |

These are backend phases after a job exists. Progress percentages are not permission
to declare success. Bytes sent to a socket are not necessarily bytes durably stored
by Telegram. If a transport does not report trustworthy progress, show elapsed time
and activity rather than an invented percentage.

The database records transitions. Redis holds short-lived byte progress. Polling
reads both; losing Redis does not erase the durable job or authorize another send.
A stale progress timestamp should be visible as unavailable/stale information.

## 7. Why atomicity stops at our database

Atomic means all changes in a transaction commit together or none do. PostgreSQL
can do that for the job and file record. It cannot force Telegram to participate.

Suppose Telegram accepted a file, but the worker crashed before saving the receipt.
Rolling back our database cannot undo that Telegram message. Saving success first
would instead risk a database record for a file that Telegram never accepted.

We therefore record intent, preserve receipts, verify outcomes, and reconcile gaps.
An outbox is the database list of work to publish. Saving job plus outbox together
avoids forgetting to queue accepted work. Publication can still happen twice, so
each consumer needs guarded ownership. This is recoverability, not a guarantee of
exactly-once Telegram side effects.

## 8. Scheduling: four different questions

| Question | Mechanism |
| --- | --- |
| Can we accept these bytes safely? | Staging quota and receipt admission |
| Whose eligible operation should start next? | Fair queueing and aging |
| Is the required capacity free? | Slots, active-byte budgets and health checks |
| Who currently has permission to execute? | Reservations and fencing |

Do not use one number for all four questions. A bot count does not specify RAM,
network speed, channel permission, or the amount of staged data we can retain.

## 9. Workers and bot slots

A worker is a running process that executes operations. A worker slot is one unit
of its allowed transfer concurrency. A bot slot is one unit of allowed concurrent
activity for a particular bot. Slots are our policy; they are not objects created
by Telegram or proof of a Telegram performance allowance.

Example: worker A permits two transfers, but bot B permits one. If B is busy, A may
use another eligible bot or wait. If every worker is busy, adding a bot cannot start
another transfer. If the channel is saturated, adding workers cannot fix that either.

The scheduler acquires all required capacity together. It must not hold a bot while
waiting forever for a worker, while another operation holds a worker waiting for a
bot. Consistent lock order and all-or-none acquisition prevent that circular wait.
Only short database transactions hold locks; the network transfer runs afterward.

## 10. User fairness and size-aware credit

Without per-user limits, one user can submit hundreds of uploads and occupy every
worker. Start with at most two active uploads per user and rotate between eligible
users. These are configurable proposal values.

Simple rotation gives equal turns but not equal workload: a 1 MiB turn and a 1 GiB
turn are very different. Weighted deficit round robin adds scheduling credit to
active users each round. Weight sets relative share. Cost is estimated bytes, with
a minimum charge so tiny files still account for request overhead.

For a teaching example, suppose the credit increment is 100 MiB:

| User | Next file | First-round result |
| --- | --- | --- |
| A | 20 MiB | Can start; 80 MiB remains |
| B | 500 MiB | Saves 100 MiB and waits for more credit |
| C | 80 MiB | Can start; 20 MiB remains |

B becomes credit-eligible after enough rounds. Rounds are scheduling iterations,
not seconds, and credit does not create physical capacity. In production the plan
starts with a 16 MiB quantum and can advance credit efficiently without spinning.
There is no charge to the user; this is internal scheduling bookkeeping.

This adaptation schedules whole uploads. We do not assume Telegram transfers can
be preempted like CPU tasks. It does not deliver exact equal bandwidth; a slow
network path can keep a slot occupied longer than an equally sized fast transfer.

## 11. Active-byte budgets and starvation

An active-byte budget counts the total sizes of currently running transfers. With
a 2 GiB budget, two 900 MiB uploads fit, but another 500 MiB does not. This limits
outstanding work. A 900 MiB streaming transfer might use only small buffers; it
does not mean 900 MiB RAM is reserved.

Starvation means a job never gets service because others continually overtake it.
Credit alone does not solve a large job's need for capacity. Aging gives long-waiting
eligible jobs stronger consideration. A bounded scheduling hold can stop new small
jobs using the particular capacity a large job needs, allowing existing work to drain.

The hold is not a worker lease: no worker or bot is being occupied by a sleeping
job. It changes new admission decisions. Recheck permissions and backend health;
an impossible job must not freeze everyone. Finite waits require capacity eventually
being available; no algorithm can promise timely completion through indefinite outage.

Configure hard budgets to fit at least one maximum accepted file or explicitly reject
that size. Do not accept a 2 GiB file into a queue whose hard maximum is 1 GiB and
leave it waiting forever. At the other end, cap pending count and staging bytes so
fairness cannot be bypassed by exhausting the receipt queue first.

## 12. Resource policy table

These initial test values can change after benchmarks. Each has a separate purpose.

| Policy | Initial choice | Effect |
| --- | --- | --- |
| Deployment transfers | 4 | Bounds total execution capacity |
| Transfers per worker | 2 | Limits per-process concurrent transfer work |
| Transfers per bot | 1 | Conservative bot concurrency |
| Transfers per channel | 2 | Limits pressure on one destination |
| Transfers per user | 2 | Prevents one user's queue occupying every worker |
| Active bytes per user/global | 4 GiB / 8 GiB | Bounds estimated running workload |
| User weights | Equal | Same initial service share for every user |
| Service-class weights | Interactive 4, background 1 | Prioritizes user actions while preserving background opportunities |
| Background concurrency | 1 | Bounds RAIC competition |
| Aging threshold / hold | 120 / 120 seconds | Protects eligible older jobs without an unbounded hold |
| Running lease / renewal | 90 / 20 seconds | Detects lost ownership and renews healthy work |
| Direct mode | Disabled; 5 MiB ceiling if enabled | Optional foreground exception with limited recovery |

Staging and scratch capacities must be sized for actual disks/buckets. Memory is
measured and constrained separately. Bandwidth can be paced with a token bucket:
tokens refill at an allowed byte rate, and reads/writes consume tokens. A burst
allowance permits a short faster transfer. Request-rate tokens use requests instead
of bytes. Neither token type replaces user scheduling credit.

Each worker needs an enforceable process/container memory budget and bounded queues.
S3 clients, multipart encoders, proxy buffering, download queues and open connections
must be checked. A global multi-host bandwidth limit requires shared grants; applying
the same local limit to ten workers permits roughly ten local allowances.

## 13. Reservations, renewal and expiry

A reservation is a recorded grant:

> Attempt 17, owned by this worker incarnation, may use bot slot 2 until time T.

It includes the job, attempt, resource, worker incarnation, ownership generation,
and expiry. An incarnation changes when a worker restarts, even on the same machine.
TTL means time to live: how long the grant lasts without renewal.

A live worker renews active grants. Completing work releases them. A worker that
cannot renew stops starting new side effects. The owner checks its generation before
send and on every state mutation. A process can pause between checking and sending;
there is still an external-call race that our database alone cannot eliminate.

```mermaid
sequenceDiagram
    participant A as Worker A
    participant DB as Registry
    participant T as Telegram
    participant R as Reconciler
    A->>DB: Claim attempt and slot
    A->>DB: Record send intent
    A->>T: Start transfer
    Note over A: Worker loses contact
    R->>DB: Detect expired lease
    R->>DB: Fence old owner and mark unknown
    R->>T: Investigate through authorized transport
    alt Verified message exists
        R->>DB: Finalize recorded result
    else Outcome remains uncertain
        R->>DB: Review required and retain source
    end
```

Fencing is rejecting writes from an outdated ownership generation. It protects our
database. Telegram does not know our generation, so it cannot prevent a transfer
already accepted by Telegram. An old worker may contribute a late receipt as evidence
but cannot overwrite the current attempt's decisions.

## 14. If the worker dies, what happens to its bot?

The bot account does not die with the process. Its particular reservation becomes
uncertain. Keep these decisions separate:

1. Is the old worker still allowed to change our job state? After fencing, no.
2. Is the Telegram operation still executing? Investigate; TTL does not answer it.
3. Can this bot serve unrelated work? Only after its protected capacity can safely
   be reclaimed, or an explicit reviewed decision accounts for the uncertainty.
4. Can this file be sent again? Only with non-delivery evidence or explicit reviewed
   authorization acknowledging possible duplicates.

Before-send failures can often requeue safely. During-send crashes require
reconciliation. A dead local process may have handed work to a surviving session
owner or Telegram gateway, so local process death does not settle provider outcome.

Quarantine only the affected resource/capacity where possible. Do not mark all bot
credentials invalid because one worker disappeared. Notify the superadmin of active
job uncertainty/capacity loss, group related incidents, and report recovery. Complete
Telegram outage can also prevent Telegram alerts; external checks and another
configured notification path belong to item 12.

## 15. Rescheduling and bounded retry

Rescheduling records when a job becomes eligible and lets the worker do other work.
The file stays in staging. We do not make transfer workers sleep while holding slots.

For confirmed retryable failure, the proposal is three retries after the original
attempt, delayed 5, 15 and 45 seconds plus a little random delay. Randomness prevents
many failed workers returning at the exact same moment. Telegram's required wait is
always respected, even if longer. Reconciliation has its own probe schedule and does
not consume the resend allowance merely by checking an outcome.

Retry is not always appropriate. Invalid permission needs permission repair;
corruption needs usable source bytes; an unknown accepted message needs investigation.
After bounded automatic work, show failed or review-required with a specific reason.
An owner clicking retry cannot override these distinctions.

## 16. Permissions and health rules

Three permissions are independent: the user may upload to their assigned destination,
the chosen Telegram identity may write there, and the worker may read the staged
source. Every one must hold. API-key revocation and account restrictions must be
checked before new sends, not only when bytes initially arrive.

Bot-global invalid credentials disable that bot. Lost membership affects its relation
to a channel. Rate limits create a timed cooldown. A worker crash affects worker
health and attempt certainty, not necessarily bot credentials. This classification
avoids unnecessarily disabling the whole pool or blindly trying every bot.

Review requires staff authority and recorded reasons. Users see their own phases and
safe explanations, not raw storage locations, credentials, channel history, or other
users' failures. Feature flags can disable an operation, never its authorization or
duplicate-prevention checks.

## 17. Session owners and multiple machines

A session owner is the one running process opening a particular Telegram user session.
Workers submit operations to it using private authenticated communication. It records
operation IDs and receipts so repeating a request can return existing state instead
of sending again.

Multiple independent Telegram sessions can have different owners and run in parallel,
provided each has the relevant channel permissions. Copying the same session file
onto two servers and opening both is not a safe way to multiply capacity. An expired
distributed lease does not terminate the old Telegram connection.

Initial failover of one session requires confirmed old-owner shutdown or infrastructure
fencing before a new opener starts. Independent authorized sessions can handle other
jobs while recovery happens. The Local Bot API gateway from item 1 is separate
software; it must not be confused with this Telethon session-owner service.

## 18. Checksums and replacement bytes

SHA-256 is a fingerprint derived from file contents. The same bytes produce the same
fingerprint, regardless of filename or when they were uploaded. A fingerprint first
calculated by the server describes received bytes, not proof of the user's intended
original file. It is useful for finding changes between staging and worker retrieval.

We deferred client hashing. A regular SDK file can be reread, but a generated one-pass
stream may not be rewindable. Hashing before upload could require an extra read or
temporary local spool; hashing during upload would require checksum finalization.
Those CPU, disk, latency and protocol choices are future work, not hidden SDK changes.

If staged bytes are unusable and no valid copy exists, the user must provide bytes
again. Keep the logical job and evidence, but create a new source version. Browser
access to the original file may be lost after reload, requiring reselection. Do not
replace an uncertain in-flight operation automatically. Do not claim the replacement
matches an original whose trustworthy digest was never known.

## 19. What tests must demonstrate

The release must exercise duplicate delivery, lost publication acknowledgement,
worker death before/during/after send, failed DB finalization, corrupted source,
stale-owner return, concurrent bot claims, storage outage, session-owner partition,
and recovery on another machine. Each test must establish actual stored state and
provider-call count, not merely assert that a mocked method was called.

Fairness tests mix tiny and large files across users, keep background work queued,
and verify eligible large jobs eventually obtain capacity under finite healthy load.
Memory tests measure actual peak process use at configured concurrency. PostgreSQL
tests verify locks and constraints; SQLite tests cannot establish those guarantees.

## 20. Reading and handover

The algorithmic ideas come from several fields rather than one OS feature:

- [OS scheduling and starvation prevention](https://pages.cs.wisc.edu/~remzi/OSTEP/cpu-sched-mlfq.pdf)
- [Fair queueing and deficit round robin research](https://cseweb.ucsd.edu/~varghese/publications.html)
- [Database row locks for concurrent claims](https://www.postgresql.org/docs/current/sql-select.html)
- [Lease expiry and fencing cautions](https://redis.io/docs/latest/develop/clients/patterns/distributed-locks/)
- [Celery acknowledgement and crash behavior](https://docs.celeryq.dev/en/stable/userguide/tasks.html)
- [Redis broker redelivery timing](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)
- [Memory and I/O resource controls](https://cdn.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html)

These sources explain principles. Our exact limits and adaptation need measurement
and failure tests. Read the implementation plan for the decisive proposed settings
and acceptance criteria. At implementation completion, remind the user to convert
this guide and the plan to PDF; no scheduled date was requested.
