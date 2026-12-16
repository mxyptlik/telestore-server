# TeleStore Local Bot API Gateway Brief

Status: implementation-ready design, not yet implemented

Last updated: September 9, 2026

## Purpose

This document explains TeleStore's current Telegram storage workflow and the
proposed self-hosted Telegram Bot API gateway. It is written so that the project
owner can review it later, or give it to a coding agent as the implementation
brief without relying on the original conversation.

## Executive Decision

Keep two supported modes:

1. `hosted`: TeleStore calls Telegram's public Bot API. Bot upload is limited to
   50 MB and bot download through `getFile` is limited to 20 MB.
2. `local`: TeleStore calls a self-hosted Telegram Bot API server launched with
   `--local`. It supports bot uploads up to 2,000 MB and downloads without the
   hosted Bot API file-size limit.

Hosted mode remains the compatibility default. Local mode is opt-in. TeleStore
must detect/configure capabilities instead of scattering hard-coded file limits.

Official references:

- Telegram Bot API: https://core.telegram.org/bots/api
- Hosted versus local limits: https://core.telegram.org/bots/features
- Official gateway source and migration procedure:
  https://github.com/tdlib/telegram-bot-api
- Telegram MTProto file transfer details: https://core.telegram.org/api/files

## Current Reality

TeleStore consists of:

- React dashboard and Python SDK as clients.
- Django as the control plane for users, API keys, ownership, sharing and file
  metadata.
- Celery and Redis for asynchronous upload dispatch.
- `UPLOAD_STAGING_DIR` as temporary durable handoff between Django and workers.
- Telegram channels as the durable file-content store.
- Bot API clients for smaller files and a Telethon user session for larger files,
  fallback, channel management, forwarding and some downloads.

Current routing uses 20 MiB as the bot threshold. This is deliberately based on
the hosted Bot API's download limit, not its upload limit. It ensures that every
bot-uploaded file can also be retrieved through the same hosted Bot API route.

Current dashboard upload sequence:

1. Browser uploads to Django.
2. Django writes staging and creates `UploadJob`.
3. Django queues a Celery task and returns job identifiers.
4. The browser polls durable job status.
5. Up to 20 MiB uses the bot pool; larger files use Telethon.
6. Success creates `StoredFile` and deletes staging.
7. Failure retains staging for guarded retry.

Current API and SDK behavior:

- Small default API upload may complete synchronously.
- Dashboard and explicit async SDK/API uploads return a pending job.
- `client.upload()` waits and returns an `UploadedFile`.
- `client.upload_async()` returns the pending job.
- Status, resume waiting and failed-job retry are available.
- Retry only accepts a failed job and does not resend bytes.

## Why The Limits Appear To Conflict

Telegram has several different APIs and limits:

| Route | Upload | Download | Meaning for TeleStore |
| --- | ---: | ---: | --- |
| Public hosted Bot API | 50 MB | 20 MB | A bot may upload 20-50 MB, but TeleStore cannot retrieve it through hosted `getFile`. |
| Local Bot API with `--local` | 2,000 MB | No Bot API size limit | Bots can cover practically all of TeleStore's current 2 GB range. |
| MTProto/Telethon user client | Account/config dependent | Chunked MTProto | Existing large-file route and fallback; requires careful session ownership. |

The local gateway does not replace Telegram storage. It is an HTTP gateway that
talks to Telegram. Files sent into channels remain Telegram messages. Local mode
also supports uploading by an absolute local path, which avoids a second HTTP
copy when the gateway and worker share the staged file.

## Future Reality

In local mode, the preferred flow becomes:

1. Django stages the file and creates the job exactly as today.
2. The dispatcher chooses a bot for every file within the configured local Bot
   API maximum.
3. Celery passes an absolute shared-storage path to the local gateway.
4. The gateway uploads the content to Telegram and returns message/file metadata.
5. TeleStore records owner, bot, channel, message ID, file ID, name, MIME and size.
6. Successful staging is removed; failed staging follows the existing retention
   and retry rules.
7. Downloads call the local gateway and are streamed through the delivery layer.
8. Telethon becomes a controlled fallback and remains available for operations
   that the Bot API cannot perform.

This removes the public Bot API's 20 MB download bottleneck and avoids routing
ordinary large files through one Telegram user session.

## Local Laptop Requirements

A VPS, VPC, domain and public IP are not required for development.

Required on the Windows laptop:

- Docker Desktop with WSL 2 support.
- Outbound internet access to Telegram.
- Telegram `api_id` and `api_hash` obtained from the owner's Telegram developer
  account. These are gateway credentials, not bot tokens.
- One disposable test bot created with BotFather.
- Existing Django, Celery and Redis development services.
- A shared directory mounted at the same usable path into the Celery worker and
  local Bot API container.
- Free disk for staging, gateway temporary data and safety headroom. Plan for at
  least two maximum-sized simultaneous files per active transfer, then validate
  actual gateway retention under load.

The gateway accepts HTTP internally and defaults to port 8081. No inbound internet
port is needed when every caller is on the laptop/Docker network.

## Production Requirements

A single adequately sized VPS can run the first production version. A VPC is
optional; private networking is mandatory in practice.

Production components:

- Django web service.
- Celery upload workers.
- Redis broker and shared Django bot-state cache.
- PostgreSQL.
- Telegram Local Bot API server in `--local` mode.
- Shared staging volume or object-storage handoff.
- Persistent gateway working directory.
- Reverse proxy/TLS only if the gateway must be reached outside its private
  network.
- Monitoring for disk, memory, queue age, upload duration, gateway health,
  provider rate limits and failed retained staging.

The gateway must not be exposed publicly without strong network access controls.
Bot tokens, `api_id`, `api_hash` and Telethon session files remain environment or
secret-manager values and must never enter Git, logs or chat.

## Bot Count And Pool Limits

One Local Bot API server can handle multiple bot tokens. Telegram's official
gateway documentation does not publish a simple fixed maximum number of bots per
server. Therefore TeleStore must not encode an invented limit such as 20.

There are three distinct limits:

1. Bot creation limit: BotFather/account policy controls how many bots an owner
   can create. A stable official public number was not found. Verify the account's
   current BotFather behavior before procurement or capacity promises.
2. Gateway capacity: CPU, RAM, disk, open files and network determine how many
   active bot sessions/transfers one gateway instance can handle. This must be
   measured with TeleStore's file-size and concurrency distribution.
3. Telegram limits: sending/flood limits remain server-side and are not removed
   by self-hosting. They generally apply per bot or operation. A bot cannot be
   actively moved back and forth between hosted and local gateways to evade them.

Twenty bots is a reasonable load-test target, not a guaranteed platform limit.
Start with one test bot, then 2, 5, 10 and 20 while recording transfer throughput,
queue delay, memory, file descriptors, disk and Telegram rate-limit responses.

A bot should have one active Bot API home. Telegram documents that bots must be
logged out from the hosted endpoint before moving to the local server. A bot
logged into multiple gateways is not guaranteed to receive updates correctly.

## TeleStore Implementation Plan

### 1. Configuration And Capability Model

Add settings:

```text
TELEGRAM_BOT_API_MODE=hosted|local
TELEGRAM_BOT_API_BASE_URL=http://telegram-bot-api:8081
TELEGRAM_BOT_API_LOCAL_PATHS=true|false
TELEGRAM_BOT_API_MAX_UPLOAD_BYTES=2000000000
TELEGRAM_BOT_API_MAX_DOWNLOAD_BYTES=
TELEGRAM_BOT_API_HEALTH_TIMEOUT=5
```

Do not add secret values to an example. Existing `TELEGRAM_API_ID`,
`TELEGRAM_API_HASH`, `TELEGRAM_BOT_TOKEN` and `TELEGRAM_BOT_TOKENS` remain.

Create a single gateway adapter that constructs Bot API method/file URLs and
reports capabilities. Replace hard-coded `api.telegram.org` URLs. Hosted adapter
capabilities are 50 MB upload and 20 MB download; local capabilities come from
validated settings with safe maximums.

### 2. Backward-Compatible Routing

- Hosted mode initially preserves the current 20 MiB conservative behavior.
- Add an optional hosted hybrid policy: bot upload through 50 MB, with files above
  20 MB downloaded by Telethon using their stored message ID.
- Local mode routes files through bots up to the lower of TeleStore's 2 GB limit
  and the configured gateway limit.
- `upload_large_file_task` keeps its public name and signature. Internal
  dispatchers may call new adapters without breaking integrations or tracing.
- Existing API paths and SDK `upload()` return type stay stable.

### 3. Local-Path Upload

When local paths are enabled:

- Confirm staging is inside an approved shared root.
- Resolve and validate the absolute path; reject traversal/symlink escapes.
- Translate host/container paths through explicit mount configuration.
- Send the gateway a supported local file URI/path rather than multipart bytes.
- Never accept an arbitrary client-supplied server path.
- Keep task attempt fencing and success-only staging cleanup.

Multipart upload remains the fallback when shared paths are unavailable.

### 4. Download Path

- In local mode, handle absolute `getFile` results without exposing local paths.
- Stream through a bounded file-delivery response; do not load multi-gigabyte files
  into Django memory.
- Preserve private/public/signed-link authorization before gateway access.
- Keep filename, MIME, CSP, content-disposition and no-store protections.
- Support range requests or an internal-server redirect only after authorization
  and deployment threat review.

### 5. Bot Pool Coordination

- Move cooldown and membership state to shared Redis cache.
- Add atomic in-flight reservations per bot.
- Select using active transfers, failure/cooldown state and historical count.
- Classify permission, flood/rate-limit, transient network and permanent errors.
- Honor Telegram retry delays rather than immediately moving all traffic.
- Release reservations in every success/failure path.
- Do not treat more bots as a substitute for measured concurrency and backpressure.

### 6. Gateway Lifecycle

Add management operations with safe dry-run behavior:

- Check local gateway health/capabilities.
- Test one configured bot against the selected endpoint.
- Produce the hosted `logOut` migration request for an explicitly named bot only.
- Verify the bot works locally before enabling it.
- Document rollback/move-back using Telegram's `close`/`logOut` procedures.

Migration must never automatically log out every production bot.

### 7. Deployment

Add a Docker Compose development profile containing Redis and the Local Bot API
gateway, with explicit volumes and localhost-only gateway port binding. Do not
bake credentials into images or Compose files.

For production, define separate web and worker startup, health checks, restart
policy, shared staging, secret injection, resource limits and backup of metadata
and gateway state. Telegram remains the file-content store; local operational data
still needs lifecycle management.

### 8. Tests And Acceptance

Unit tests must cover hosted and local URL construction, capabilities, threshold
routing, path validation, task idempotency, retained retry, sanitized errors and
shared bot reservations without network access.

Use one disposable bot/channel for opt-in integration tests:

- 1 MB upload/view/download/delete.
- Approximately 20 MB boundary.
- Approximately 50 MB boundary.
- 100 MB and 1 GB local-gateway transfer, subject to available resources.
- Timed and revoked public links.
- Worker restart during upload.
- Gateway unavailable before and during transfer.
- Failed job retry without browser byte resend.
- Two simultaneous bots and increasing concurrency stages.
- Byte-for-byte integrity verification after download.

Do not make 2 GB part of ordinary CI. Run it as a controlled capacity test.

Success criteria:

- Hosted behavior remains compatible.
- Local mode uploads and downloads over hosted limits successfully.
- No credentials or local paths reach client responses/logs.
- Django process memory does not scale linearly with file size on the tested
  download route.
- Duplicate/retried tasks create one final StoredFile.
- Gateway failure produces recoverable job state.
- All existing backend, SDK and frontend tests remain green.

## Rollout Plan

1. Implement adapter/configuration with hosted mode as default.
2. Add local Docker development profile.
3. Create one disposable BotFather bot.
4. Call hosted `logOut` for that bot only.
5. Start the gateway with `--local` and test small files.
6. Test boundary and larger files with integrity checks.
7. Exercise retry, outage and restart scenarios.
8. Load test 2, 5, 10 and 20 bots if those tokens are available.
9. Deploy one private production gateway with a small bot subset.
10. Expand only after monitoring shows safe capacity.

## Hybrid Upload Architecture

The Local Bot API server's 2,000 MB upload capability is a transport ceiling. It
must not be treated as the maximum size for a synchronous browser request. The
synchronous threshold protects Django workers, reverse-proxy timeouts, browser
connections and the cost of restarting an interrupted upload.

Use configurable routing with these initial defaults:

| File size | Default route | Reason |
| --- | --- | --- |
| Up to 20 MiB | Direct synchronous relay | Short request and inexpensive restart. |
| 20-50 MiB | Staged asynchronous upload by default; optional direct API fast path | Balances speed with recovery; 50 MB is the hosted Bot API upload ceiling. |
| Above 50 MiB | Resumable staging followed by asynchronous Telegram transfer | Avoids tying up a web request and preserves retryable bytes. |
| Near 2 GiB | Always resumable and staged | Timeout and restart costs are unacceptable for a single request. |

These values are operational defaults, not product truths. Instrument real
transfer time, failure rate and memory use, then tune them per deployment.

"No staging" means no durable TeleStore-managed handoff. Django may still spool
multipart request content to a temporary file. A true socket-to-Telegram relay
would couple Telegram failure to the browser request and cannot provide a durable
Celery retry after the browser disconnects.

For one-host local-gateway deployments, staging can be a short-lived file on a
shared volume. Django, Celery and the gateway can access the same path, avoiding
an additional network upload to object storage. For workers on separate hosts,
use a provider-neutral staging interface backed by S3-compatible object storage.
Cloudinary is not the preferred backend because TeleStore stages arbitrary binary
objects rather than media transformations and delivery assets.

## Resumable Upload State Machine

The user-facing state must distinguish receiving bytes from durable Telegram
storage. Never label a file "uploaded" merely because staging completed.

Normal path:

```text
created -> receiving -> received -> queued -> transferring -> verifying -> stored
```

Recovery paths:

```text
receiving -> interrupted -> receiving
queued/transferring -> retry_scheduled -> transferring
transferring -> outcome_unknown -> reconciling -> stored
transferring -> outcome_unknown -> reconciling -> retry_scheduled
any recoverable state -> failed
```

State rules:

- `receiving` means bytes are moving from the device to TeleStore staging.
- `received` means expected size and checksum are valid in staging.
- `queued` means durable job state exists and a worker may claim it.
- `transferring` means a worker is sending the file to Telegram.
- `verifying` means Telegram accepted the request and TeleStore is validating and
  committing the resulting identifiers.
- `stored` means Telegram acceptance and the metadata transaction both completed.
- `outcome_unknown` means Telegram may have accepted the upload but the response
  was lost. Do not blindly resend from this state.
- `reconciling` searches recent channel messages using a correlation marker. It
  finalizes an existing upload if found and retries only when absence is known.
- `failed` must include a deterministic, sanitized reason and whether retry is
  possible without selecting the file again.

There is no distributed transaction spanning the browser, staging, database,
Celery and Telegram. Correctness comes from legal state transitions, atomic job
claims, idempotency keys, checksums, guarded retries and reconciliation.

## Upload Session Contract

A future resumable client protocol should provide endpoints to create an upload
session, append an ordered byte range, inspect confirmed ranges, complete, cancel
and resume. Preserve the existing single-request API and Python SDK behavior.

During receipt:

1. Record the expected filename, MIME type and total size.
2. Write each range to an incomplete temporary object.
3. Compute or accumulate a SHA-256 checksum without loading the whole file into
   memory.
4. Never queue an incomplete object.
5. Finalize staging only after size and checksum validation.
6. Expire abandoned sessions and partial objects using a lifecycle policy.

The first local implementation may require ordered chunks. The storage interface
must leave room for S3-compatible multipart upload, where the browser receives
short-lived, narrowly scoped presigned URLs and uploads parts directly. TeleStore
must authenticate session creation and completion, constrain object names and
sizes, and never expose general bucket credentials.

Keep the staged object after a recoverable Telegram failure. Delete it only after
Telegram success and metadata commit, or after an explicit cancellation or
retention expiry. Cleanup itself must be tracked and retryable.

## Upload Job Data And Observability

Each job should record:

- Owner user and optional API-key identity.
- Original filename, MIME type, expected size and SHA-256 checksum.
- Selected route: direct or staged.
- Staging backend and opaque object reference.
- Confirmed received bytes.
- Telegram transport: hosted bot, local bot gateway or user session.
- Selected bot and reservation identifier.
- Current state, deterministic state reason and retryability.
- Attempt count, next retry time and last categorized error.
- Correlation marker, Telegram message ID and Telegram file ID.
- Created, receipt-completed, queued, transfer-started and completed times.
- Cleanup state and cleanup time.

Measure these durations separately:

1. Device to staging.
2. Queue wait.
3. Staging to Telegram.
4. Verification and metadata commit.
5. End-to-end time until `stored`.

Also measure throughput per network hop, resumed bytes, retry count, failure
category, worker memory and abandoned-staging cleanup. This evidence determines
whether the direct threshold should be raised or lowered.

## Bot Pool Through The Local Gateway

The gateway is a shared Telegram transport. TeleStore remains responsible for
bot selection, reservations, health and retry policy. A gateway does not combine
several bots into one larger per-file limit.

Upload flow:

1. The dispatcher determines the file route and required capabilities.
2. TeleStore atomically leases one eligible bot using PostgreSQL row locking or
   a Redis lease with expiry.
3. The selected bot must be active, outside cooldown, known to have target-channel
   access and below its configured concurrency limit.
4. Celery sends the file to the configured gateway using that bot's token.
5. TeleStore stores the returned Telegram identifiers and releases the lease.

Selection should prioritize bots with confirmed channel access, no cooldown and
the lowest active workload. Historic `file_count` may break ties, but it is not a
substitute for current-load accounting.

Failure policy:

- Retry transient network failure on the same bot with bounded exponential
  backoff.
- Apply Telegram's requested delay after a flood or rate-limit response.
- Invalidate cached membership and re-verify once after a channel-access error.
- Disable or cool down a bot after persistent bot-specific failure.
- Release its lease and try one other eligible bot when policy permits.
- Reconcile an unknown Telegram outcome before selecting another bot or resending.

Track active leases, recent failures, cooldown expiry, target-channel membership,
last successful request and gateway health. Membership checks should be cached
with explicit invalidation instead of repeated for every upload.

Begin with one private gateway instance and a disposable bot. A second gateway
can later provide failover, but active-active deployment requires validated
gateway persistence and routing semantics. The official documentation does not
publish a fixed maximum bot count for one local gateway, so capacity must be load
tested rather than advertised. Telegram's per-bot limits continue to apply.

## Backward Compatibility

- Keep hosted gateway mode as the default.
- Do not rename or change the public contract of `upload_large_file_task`.
- Route new upload-job behavior through a dispatcher around the existing task.
- Keep `POST /files/upload/` synchronous and final-result oriented by default.
- Preserve async opt-in and dashboard asynchronous behavior.
- Keep Python `client.upload()` returning `UploadedFile` by waiting internally.
- Keep `client.upload_async()`, status inspection and failed-job retry for advanced
  callers.
- Add resumable SDK methods without removing existing upload methods.

## Implementation Sequence For This Combined Design

1. Add capability-based gateway configuration and the local Docker profile.
2. Formalize upload states and enforce legal transitions in one service module.
3. Extend `UploadJob` with integrity, progress, timing, transport and
   reconciliation fields.
4. Add the hybrid dispatcher while preserving existing task and API contracts.
5. Implement direct relay for the configured small-file threshold.
6. Implement resumable staging sessions and incomplete-object lifecycle cleanup.
7. Add SHA-256 and size validation before Telegram dispatch.
8. Implement atomic bot leases, cooldowns, membership cache and bounded fallback.
9. Add unknown-outcome reconciliation using correlation markers.
10. Reflect every state and retry capability in the dashboard and Python SDK.
11. Add structured metrics, sanitized logs and operational alerts.
12. Test interruption, corruption, duplication, worker restarts, gateway outages,
    bot fallback, cleanup and backward compatibility before rollout.

## Known Risks And Non-Goals

- Self-hosting does not remove Telegram flood/rate limits.
- Local gateway availability becomes part of TeleStore availability.
- Local mode permits powerful filesystem behavior; path validation and private
  networking are security boundaries.
- A laptop is suitable for development, not continuous production.
- This gateway work does not replace the tracked backup/recovery implementation added
  later in `core/recovery.py`; the two systems must be integration-tested together.
- This work does not rotate credentials already exposed in Git history.
- BotFactory account limits and real gateway capacity need confirmation; do not
  advertise an unsupported bot count or throughput number.

## Inputs Needed Before Implementation

Non-secret decisions:

- Development-only first, or development plus a named production host.
- Docker Desktop availability and approximate free disk on the laptop.
- Whether hosted hybrid mode (bots upload 20-50 MB, Telethon downloads) is wanted.
- Initial concurrency target and whether 20 bot tokens actually exist.

Secrets, supplied only through the local environment/secret manager:

- Telegram `api_id`.
- Telegram `api_hash`.
- One disposable test bot token initially.

No implementation should request that these secrets be pasted into chat.
