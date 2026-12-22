# Upload Configuration Guide

This guide covers the environment settings that control TeleStore's upload path.
They are deployment policy, not a promise that Telegram or the network will deliver
the same throughput. Start conservatively, measure real jobs, then adjust one limit
at a time.

## 1. The two kinds of limits

**Admission limits** decide whether a new job may start. They protect the database,
worker disk and upstream network from overload.

**Transfer limits** decide how many already-admitted jobs may send to Telegram at
once. They do not increase Telegram's own rate limits or file-size limits.

The effective limit for a job is the smallest relevant value. For example, a user
uploading to one channel is limited by global, worker, user, channel and Telegram
session capacity at the same time.

## 2. Recommended starting configuration

For one web process, one worker host, one Telegram user session and modest testing:

```env
UPLOAD_STAGING_BACKEND=filesystem
UPLOAD_GLOBAL_CONCURRENCY=4
UPLOAD_WORKER_CONCURRENCY=2
UPLOAD_BOT_CONCURRENCY=1
UPLOAD_CHANNEL_CONCURRENCY=2
UPLOAD_USER_CONCURRENCY=2
UPLOAD_USER_ACTIVE_BYTES=4294967296
UPLOAD_GLOBAL_ACTIVE_BYTES=8589934592
TELEGRAM_SESSION_TRANSFER_CONCURRENCY=2
UPLOAD_LEASE_SECONDS=90
UPLOAD_HEARTBEAT_SECONDS=20
```

Start the one process that owns this Telegram session with a threads pool:

```powershell
celery -A TeleStore worker -Q telegram-session -P threads -c 2
```

Keep `-c` at or below `TELEGRAM_SESSION_TRANSFER_CONCURRENCY`. The default stays at 2:
FloodWait is now waited out correctly (see `TELEGRAM_FLOOD_WAIT_MAX_SECONDS`), but a
higher value has not been measured against a real account. Raise it one step at a
time while watching FloodWait warnings in the worker log. A pool of several Telegram
user sessions is not implemented; one session file has one owner process. Do not run a second
process with the same `TELEGRAM_SESSION_DIR`: the Telethon session file is SQLite
state and has one owner process.

## 3. Configuration reference

API uploads return HTTP 202 with a task ID by default, including small files. Pass a UUID in the `Idempotency-Key` header to recover the same job by resending the same filename and bytes with the creating API key. The Python SDK supplies this header and waits for the result from its synchronous `upload()` method. If the request is interrupted, reuse the exception’s `idempotency_key` with the same input.

For hosted gateways with a request-body deadline, use `upload_resumable()` or `upload_resumable_async()` (SDK 0.2.2 and later). Persist the request UUID before submitting the same seekable file, and use smaller chunks for slow connections. The API uses the same creating key and request UUID for initial receipt creation and durable job recovery:

| Request | Contract |
| --- | --- |
| `POST /files/upload/api/resumable/` | Supply `X-API-Key`, a UUID `Idempotency-Key`, and JSON fields `filename`, `size_bytes`, `mime_type` and `sha256` (full source digest). Returns HTTP 201, or HTTP 200 for the same receipt/job. |
| `HEAD /files/upload/api/resumable/{upload_id}/` | Returns HTTP 204 with `Upload-Offset`, `Upload-Length`, `Upload-Status`, `Upload-Chunk-Max-Bytes`, `Upload-SHA256`, and task/job IDs when accepted. |
| `PATCH /files/upload/api/resumable/{upload_id}/` | Supply `Upload-Offset` and a bounded binary body of type `application/offset+octet-stream`. An offset conflict returns HTTP 409 with the authoritative receipt position. |
| `POST /files/upload/api/resumable/{upload_id}/complete/` | Verifies exact size and SHA-256, then returns HTTP 202 with the durable job identity. A completed receipt returns the same job. |

### Parallel chunks (protocol extension)

Clients opt in by adding `"parallel": true` to the creation JSON. When `UPLOAD_RESUMABLE_PARALLEL_ENABLED` is on, the receipt (and every receipt response) reports `chunk_mode: "parallel"`, `supports_parallel_chunks`, `max_parallel_chunks`, `received_ranges` (merged `[start, end)` byte ranges, capped at 2,048 entries with a `truncated` flag) and `received_bytes`. Without the field, or with the switch off, the receipt stays `sequential` and behaves exactly as before, so SDK 0.2.2/0.2.3 and older browsers keep working unchanged.

| Request | Parallel-receipt behaviour |
| --- | --- |
| `PATCH …/{upload_id}/` | Any offset inside the file, in any order. Bytes are written at their offset and the range is recorded durably (compare-and-swap on the receipt row, safe on SQLite and PostgreSQL). Re-sending a range already held returns HTTP 200 with `chunk: "duplicate"` and changes nothing. A partial overlap returns 409 `range_conflict`; a range another request is still writing returns 409 `range_in_flight` with `Retry-After`; more than `max_parallel_chunks` concurrent writes return 429 `too_many_parallel_chunks` with `Retry-After`. |
| `GET …/{upload_id}/` | JSON receipt including `received_ranges`, so a client resumes by sending only the gaps. |
| `GET /files/upload/resumable/` and `GET /files/upload/api/resumable/` | Unfinished receipts of the session (or of the API key) for “resume where you left off”. |
| `DELETE …/{upload_id}/` | Discards an unaccepted receipt and its partial bytes (HTTP 204; 409 once accepted). |
| `POST …/{upload_id}/complete/` | Accepted only when the ranges cover the whole file (409 `incomplete` with the ranges otherwise) and the SHA-256 matches. Browsers may send the digest here as `{"sha256": "…"}` instead of at creation, which lets them start sending before reading the whole file. |

The web app and the next SDK release use an adaptive controller: start with 2 chunks in flight, add one while measured throughput improves by at least 10 %, step back when latency climbs without a gain, halve on a failure, timeout, 429 or 5xx (honouring `Retry-After`, otherwise exponential backoff with jitter), and size chunks to take about 2–5 seconds each within [1 MiB, `UPLOAD_RESUMABLE_CHUNK_MAX_BYTES`]. It never exceeds 6 or the server’s `max_parallel_chunks`.

Server capacity: each chunk in flight holds one web worker thread. With the default gunicorn `gthread` setup (1 worker × 4 threads) keep `UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS` at 3 so one thread stays free for page and API requests; raise both together. The limit is per receipt, not per user: a user sending several files at once can occupy more threads. The web app shares one budget across all files in a tab; there is no server-side per-user cap yet.

Measure changes with `python tools/bench_upload.py` (offline simulation) or `python tools/bench_upload.py live --base-url http://127.0.0.1:8000` against a server you run.

Receipts are isolated by the creating API key, including keys owned by the same account. Reusing a UUID with a different file identity returns an idempotency conflict. A checksum failure resets the unaccepted receipt to offset zero without creating a send. An expired receipt returns HTTP 410 and cannot silently allocate another receipt with the same UUID. Check the accepted request status before intentionally starting a new upload. Browser receipts continue to require the owning session and CSRF protection.

| Setting | Default | What it controls | Change it when |
| --- | ---: | --- | --- |
| `UPLOAD_MAX_FILE_BYTES` | 2,097,152,000 bytes (2,000 MiB) | Upper bound for new files. The effective limit also considers both active byte budgets and the per-file scratch limit for S3. The browser reads the effective limit from the session response. | Raise only after checking the configured Telegram transports. Above 2 GiB requires `split_uploads` (see *Big files* above). |
| `UPLOAD_STAGING_BACKEND` | `filesystem` | Durable upload handoff backend: `filesystem` or `s3`. | Use `s3` before web and workers run on separate machines. |
| `UPLOAD_STAGING_DIR` | `upload_staging` | Local authoritative staging directory. | Move it to a durable mounted disk. |
| `UPLOAD_SCRATCH_DIR` | `upload_scratch` | Temporary worker-local copy when an object-store source needs a path. | Put it on a writable local disk. |
| `UPLOAD_STAGING_MAX_BYTES` | configured in `.env.example` | Maximum retained bytes in accepted staging records across the deployment. | Leave disk headroom for incoming requests and partial receipts, which are outside this count. |
| `UPLOAD_SCRATCH_MAX_BYTES` | configured in `.env.example` | Maximum size of one temporary materialized S3 upload. | Leave disk headroom for all workers' concurrent copies. |
| `UPLOAD_DISK_MIN_FREE_BYTES` | configured in `.env.example` | Free-disk floor checked as multipart parser files, resumable receipts, filesystem staging, direct upload temporary files, S3 disk spools and worker scratch files grow. | Reserve space for OS logs and recovery, and allow headroom for concurrent writers. |
| `UPLOAD_DIRECT_ENABLED` | `False` | Enables explicit API `?direct=true` small-file relay. | Enable only for measured small uploads; it has no durable retry bytes. |
| `UPLOAD_DIRECT_MAX_BYTES` | 5 MiB | Ceiling for explicit direct mode. | Keep modest so web requests do not become long transfers. |
| `UPLOAD_RESUMABLE_DIR` | `upload_resumable` | Private partial browser and API-key receipt directory. | Put it on a durable shared mount if web processes are separate. |
| `UPLOAD_RESUMABLE_CHUNK_MAX_BYTES` | 16 MiB | Largest accepted browser or API chunk. | Lower for constrained proxies; raise only after memory/network tests. |
| `UPLOAD_RESUMABLE_TTL_SECONDS` | 24 hours | Retention of abandoned browser and API receipts. | Balance user resume time against temporary disk use. |
| `UPLOAD_RESUMABLE_PARALLEL_ENABLED` | `True` | Lets clients that ask for it send chunks of one receipt in parallel and out of order. Off: every receipt is sequential (old behaviour). | Turn off to rule parallel chunks out while diagnosing a proxy or storage problem. |
| `UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS` | 3 | Chunks of one receipt written at the same time (1–16). Advertised to clients. | Keep below the web server's thread count; raise only with more threads/workers. |
| `UPLOAD_RESUMABLE_CHUNK_LEASE_SECONDS` | 120 | How long a chunk reservation survives a request that died mid-write before another request may take that range. | Keep above the slowest expected single-chunk request. |
| `UPLOAD_DEDUP_CHECK_ENABLED` | `False` | Enables the “already stored?” pre-check (`POST /files/upload/dedup-check/`, and `/files/upload/api/dedup-check/` limited to the same API key). The web app asks only for files up to 64 MiB and skips the upload when the account already has a live file with the same SHA-256 and size. It never shares one Telegram message between files. | Turn on when users often re-upload the same small files. Leave off if revealing “you already have this file” is unwanted. |
| `BOT_UPLOAD_MAX_SIZE` | 20 MiB | Boundary for bot versus Telethon uploads. | Raise only after selecting/validating a Local Bot API gateway or Telegram limits. |
| `TELEGRAM_BOT_API_BASE_URL` | hosted API | Bot API endpoint. | Set a private local gateway URL only after gateway deployment. |
| `TELEGRAM_LOCAL_BOT_API_USE_FILE_URI` | `False` | Pass local paths to Local Bot API instead of uploading bytes again. | Requires gateway and worker to share the exact private path. |
| `UPLOAD_WAIT_MAX_SECONDS` | 15 | Maximum server-side wait where a compatible API flow elects to wait. | Keep short so web requests do not become long-running transfers. |
| `UPLOAD_GLOBAL_CONCURRENCY` | 4 | Total active upload attempts in this deployment. | Increase only after CPU, disk and Telegram behavior are measured. |
| `UPLOAD_WORKER_CONCURRENCY` | 2 | Active attempts leased to one worker registration. | Match proven worker capacity, not Celery's advertised process count. |
| `UPLOAD_BOT_CONCURRENCY` | 1 | Simultaneous sends per bot. | Increase only after bot flood-limit testing. |
| `UPLOAD_CHANNEL_CONCURRENCY` | 2 | Simultaneous uploads into one channel. | Lower for channels that see rate limiting. |
| `UPLOAD_USER_CONCURRENCY` | 2 | Active uploads owned by one user. | Raise only if fairness and abuse controls remain acceptable. |
| `UPLOAD_USER_ACTIVE_BYTES` | 4 GiB | Total sizes of a user's active jobs. | Use to stop a few huge jobs monopolizing work. |
| `UPLOAD_GLOBAL_ACTIVE_BYTES` | 8 GiB | Total sizes of all active jobs. | Size for available disk/network, not RAM. |
| `UPLOAD_USER_PENDING_LIMIT` | 100 | Queued jobs allowed per user. | Lower for abuse resistance. |
| `UPLOAD_GLOBAL_PENDING_LIMIT` | 10,000 | Pending jobs allowed at new durable upload acceptance. | Bound database/staging pressure. Existing jobs and retries can drain independently. |
| `UPLOAD_FAIR_QUANTUM_BYTES` | 16 MiB | Scheduling credit gained per turn. | Tune only with queue-latency evidence. |
| `UPLOAD_MIN_COST_BYTES` | 1 MiB | Minimum cost charged to a scheduled job. | Avoids tiny uploads receiving free priority. |
| `UPLOAD_AGING_SECONDS` | 120 | Wait before an eligible job gains age priority. | Lower only when older jobs wait too long. |
| `UPLOAD_AGING_HOLD_SECONDS` | 120 | Bounded period in which age priority is recorded. | Keep finite so aging cannot reserve capacity forever. |
| `UPLOAD_DISPATCH_LEASE_SECONDS` | 30 | Outbox publisher claim duration. | Increase for a slower broker, not for Telegram transfers. |
| `UPLOAD_LEASE_SECONDS` | 90 | Duration of active resource reservations. | Must exceed expected heartbeat delay plus scheduling jitter. |
| `UPLOAD_HEARTBEAT_SECONDS` | 20 | How often a live transfer renews leases. | Keep comfortably below `UPLOAD_LEASE_SECONDS`. |
| `UPLOAD_RETRY_DELAYS_SECONDS` | `5,15,45` | Delays for confirmed retryable failures. | Do not use for uncertain provider outcomes. |
| `UPLOAD_RETRY_JITTER_RATIO` | 0.2 | Random retry-delay spread. | Prevents retry stampedes. |
| `UPLOAD_RETRY_WINDOW_SECONDS` | 900 | Time window from upload acceptance for scheduling automatic retries. Each delay in the retry list permits one additional attempt. | Choose a user-visible recovery window. |
| `UPLOAD_RECONCILE_DELAYS_SECONDS` | `10,30,60,120,300` | Timetable for checking uncertain Telegram outcomes. | Keep bounded; review follows unresolved work. |
| `UPLOAD_REVIEW_AFTER_SECONDS` | 900 | Age at which unresolved outcome requires review. | Set for operational response capability. |
| `UPLOAD_PROGRESS_INTERVAL_SECONDS` | 2 | Intended progress publication cadence. | Reserved for the telemetry work still outstanding. |
| `TELEGRAM_SESSION_QUEUE` | `telegram-session` | Queue routed to the dedicated user-session worker. | Change only with matching worker routing. |
| `TELEGRAM_SESSION_TRANSFER_CONCURRENCY` | 2 | Parallel sends permitted through one owned Telethon client. | Increase gradually; keep worker `-c` no larger. |
| `TELEGRAM_UPLOAD_PARTS_IN_FLIGHT` | 4 | Outstanding 512 KiB Telegram part requests per file larger than 10 MiB. | Range 1–8. Set 1 to use Telethon's sequential uploader. Measure throughput and upstream errors under realistic concurrency before raising this value. |
| `TELEGRAM_UPLOAD_PART_TIMEOUT_SECONDS` | 120 | Time limit for each part request in the bounded uploader. | A timeout, connection loss or missing acknowledgment retries the identical part once after one second. If that fails, preparation stops and the upload follows the configured pre-send retry policy. |
| `TELEGRAM_FLOOD_WAIT_MAX_SECONDS` | 120 | Longest Telegram FloodWait the part uploader waits out. All part requests of that transfer pause together, then the same part is resent. Longer waits fail the attempt and the job retry schedule applies. Short waits (below Telethon's `flood_sleep_threshold`, 60 s) are slept by Telethon itself. | Lower to free workers sooner under heavy throttling. |
| `TELEGRAM_FLOOD_WAIT_MAX_EVENTS` | 5 | FloodWaits absorbed per transfer before giving up to the job retry policy. | Keep small so a throttled session does not hold a worker indefinitely. |
| `TELEGRAM_USER_SESSION_LOCK_TIMEOUT` | 600 seconds | Maximum wait acquiring the session-file owner lock. | Lower to fail deployment mistakes sooner. |

### Big files: storing one file in several parts (Stage 2)

Telegram stores at most 2 GiB in one message. With the `split_uploads` feature flag on, a file can be larger: it is received as usual (parallel resumable chunks), grouped into **parts** of `UPLOAD_PART_SIZE_BYTES`, and every part is stored as its own Telegram message. Downloads and range requests read across the parts; the file looks like any other file to users. The flag is **off by default**; with it off nothing changes. Rollout steps are in [BIG_FILES_ROLLOUT.md](BIG_FILES_ROLLOUT.md).

How a split upload works:

1. The client creates a resumable receipt with `"parallel": true, "split": true` (the web app does this for files above 2 GiB when the session reports `upload_split.enabled`; the next Python SDK release does it with `upload_resumable(..., split=True)`). The receipt reports `chunk_mode: "split"`, `part_size`, `part_window`, `part_count` and `window_end`.
2. Chunks may arrive in any order, but only inside the **part window**: the lowest `part_window` parts whose staging bytes still exist. A chunk that ends beyond `window_end` gets HTTP 429 `part_window_full` with `Retry-After`; nothing is written. Clients send the lowest missing bytes first and wait for the window to move. Disk use per upload is therefore at most `part_window × part_size`, whatever the file size.
3. When all bytes of a part are on disk, its SHA-256 is recorded and a worker (`files.tasks.transfer_part_task`, on the Telegram session queue) uploads it under a lease. Confirmed failures and FloodWaits are retried with backoff; an unknown outcome (timeout) is resolved by looking the message up by the part's operation token after the lease expires, before anything is sent again.
4. The whole-file SHA-256 is folded part by part, in order, and its state is persisted, so a part's staging bytes can be deleted as soon as the part is stored and hashed.
5. After `POST …/complete/` the receipt is `finalizing` (HTTP 202) and needs no client. When every part is stored and the digest matches, the file is created (`completed`, with `file_id`) in one transaction. A digest mismatch ends as `failed` with `error_code`. Clients poll `GET` on the receipt; there is no task ID for split uploads.

Every Telegram deletion of a part message (abandoned upload, purge, replica removal, duplicate send) goes through a queue (`PartOrphan`): a deleter claims the row, re-checks that no file, part, replica or active upload still references the message, and only then deletes it. `python manage.py check_part_invariants` (also run every 10 minutes by Celery beat) checks the Stage 2 ledger rules against the database and raises a critical operational alert on any violation.

| Setting | Default | What it controls | Change it when |
| --- | ---: | --- | --- |
| `FEATURE_FLAGS['split_uploads']` (`FEATURE_SPLIT_UPLOADS`) | off | Split receipts, files above 2 GiB, part storage and multi-part reads. | Turn on following the rollout guide. Existing files are already one-part files (migration 0025) and read exactly as before. |
| `UPLOAD_MAX_FILE_BYTES` | 2,000 MiB | Largest file. Above 2 GiB only with `split_uploads` on (startup fails otherwise); at most 1 TiB. Single-message paths stay capped at 2 GiB whatever this says. | Suggested with the flag on: 50 GiB (`53687091200`). |
| `UPLOAD_PART_SIZE_BYTES` | 1 GiB | Size of each part (multiple of 64, 64 KiB–2 GiB). Recorded per upload, so changing it affects new uploads only. | Smaller parts retry faster and use less staging disk; larger parts mean fewer messages. |
| `UPLOAD_PART_WINDOW` | 2 | Parts of one upload that may hold staging bytes at once (1–16). Staging per upload ≤ window × part size. | Raise for throughput when disk allows; 1 is the most disk-frugal. |
| `UPLOAD_PART_LEASE_SECONDS` | 300 | Lease of a part transfer; renewed by a heartbeat while the worker lives. | Keep well above the heartbeat (a third of the lease). |
| `UPLOAD_PART_MAX_ATTEMPTS` | 8 | Automatic attempts per part. After that the part is *parked*: the receipt reports `parts_failed` and the owner can retry it. | Raise if Telegram is often unavailable for long periods. |
| `UPLOAD_PART_RETRY_MAX_SECONDS` | 600 | Ceiling of the per-part exponential backoff (5 s, 10 s, 20 s …). | |
| `UPLOAD_SPLIT_USERS` | empty (everyone) | Rollout list: empty = every account, `superusers` = superusers only, or a comma-separated list of usernames. | Use `superusers` for the owner-only rollout step. |
| `UPLOAD_SPLIT_ALLOW_SLOW_HASH` | `False` | Split uploads need the OpenSSL SHA-256 midstate backend to persist the running hash; without it they stay off unless this is set (pure-Python hashing is far slower). | Only for testing on a machine without a usable libcrypto. |
| `UPLOAD_USER_QUOTA_BYTES` | 0 (no quota) | Per-user storage quota: live and trashed files plus open receipts. New uploads beyond it get HTTP 413 `storage_quota_exceeded`. The usage page reports `quota_bytes` and `quota_used_bytes` when set. | Set when accounts must not grow without bound. |

Known limits of this release: a multi-part file cannot be restored into a different channel (restore into its own channel works, including re-copying lost parts from verified replicas); owner-console retry of a parked part is available as `files.parts.pipeline.retry_parked_part(part_id)` from a Django shell, not yet as a console button; cross-file deduplication of parts is not implemented (the duplicate pre-check above still only skips uploads).

## 4. S3-compatible staging

Set these only when `UPLOAD_STAGING_BACKEND=s3`:

```env
UPLOAD_STAGING_S3_ENDPOINT=https://s3.example.internal
UPLOAD_STAGING_S3_REGION=us-east-1
UPLOAD_STAGING_S3_BUCKET=private-telestore-staging
UPLOAD_STAGING_S3_PREFIX=telestore/staging
UPLOAD_STAGING_S3_ACCESS_KEY_ID=...
UPLOAD_STAGING_S3_SECRET_ACCESS_KEY=...
```

S3 staging is implemented for arbitrary file bytes. TeleStore streams the object to
bounded worker scratch before passing it to a Telegram transport that requires a file
path. It does not silently fall back from S3 to local disk: silently changing storage
domains could send a job to a worker that cannot read its bytes.

Set the same `UPLOAD_STAGING_DOMAIN` on the web and workers sharing one staging location. Assign a new domain when changing the bucket, prefix, endpoint, or filesystem store. Drain the old domain's retained attempts and cleanup before retiring it. A worker with a different backend or domain cannot transfer, retry, or delete an older receipt. Temporary S3 read errors before a Telegram send use the bounded retry policy. Missing objects, invalid TLS and permission errors need operator review.

## 5. Do not make these safety rules configurable

These are invariants, not tuning knobs:

1. One Telethon session file has one owning process.
2. A Telegram send with an unknown outcome is reconciled before any automatic resend.
3. Staged bytes are deleted only after Telegram receipt and database result commit.
4. Resource ownership tokens and fencing generations reject stale worker updates.
5. Staging paths, bot tokens and Telethon sessions are never returned to browsers or SDK users.

## 6. Recover a held upload

If an upload is held for staff review, run `python manage.py reconcile_upload_receipt UPLOAD_ID` from the deployment host. This looks for one exact operation marker and checks the document size and recorded channel before completing the existing job. Use `--history-limit` to inspect more of that channel's recent history. The command never sends a file. If Telegram does not provide conclusive evidence, the upload and its staged bytes stay on hold. Scheduled reconciliation gives Telegram a short time budget per pass so an unavailable session does not block the worker queue for the session lock's full timeout.

## 7. Safe tuning procedure

1. Change one setting group in a non-production environment.
2. Test same-user/same-channel, same-user/different-channel and different-user uploads.
3. Inspect queue delay, staging free space, worker scratch use, lease renewals and Telegram failures.
4. Increase only one of session, bot, channel, user or global concurrency.
5. Keep the prior values ready for rollback.

`FEATURE_OPERATIONAL_ALERTS=True` persists application-level upload failure alerts.
Set both `TELEGRAM_ALERT_BOT_TOKEN` and `SUPERADMIN_TELEGRAM_CHAT_ID` to deliver
them. This is supplementary: use an independent external uptime monitor because a
dead Django/Redis/Celery deployment cannot notify itself.
