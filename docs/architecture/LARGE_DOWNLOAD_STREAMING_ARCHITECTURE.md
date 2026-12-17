# TeleStore Large-Download Streaming Architecture

Status: implemented for the current single-host architecture

Last updated: September 11, 2026

## What This Book Explains

This document explains the problem TeleStore had when downloading large files,
the architecture chosen to solve it, the implementation plan, what was actually
built, how failure is handled, and what remains for horizontal scaling.

It is intentionally written in two layers. The first sections explain the system
without requiring deep Django or Telethon knowledge. Later sections provide the
technical contract needed to maintain, test, or extend the implementation.

## The Short Version

TeleStore stores file bytes in Telegram and stores ownership and sharing metadata
in Django. Before this work, a large file downloaded through the Telegram user
client was loaded completely into server memory before Django returned it.

That meant a 1 GiB file could require approximately 1 GiB or more of application
memory. The user also waited longer for the first byte, and an interrupted
download had to begin again.

The solution changes large downloads into a pipeline:

```text
Telegram -> Telethon iterator -> two-chunk queue -> Django -> browser or SDK
```

Only a small number of chunks are held in memory. If the browser slows down, the
queue fills and Telegram reading pauses. If the connection breaks, the Python SDK
can request only the missing byte range and continue from a `.part` file.

Public URLs, private access rules, file identifiers, and the existing SDK
`download()` behavior remain compatible.

## TeleStore's Storage Model

TeleStore is a control layer over Telegram storage:

- Django owns user identity, API keys, ownership, sharing policy and metadata.
- Telegram channels hold the durable file content.
- Bot API clients retrieve bot-uploaded files.
- A Telethon user client retrieves files that cannot use the hosted Bot API path.
- The React dashboard and Python SDK call Django, never Telegram directly.

The database record connects these worlds:

```text
StoredFile
  - TeleStore owner
  - original filename and MIME type
  - expected byte size
  - Telegram channel
  - Telegram message ID
  - Telegram file ID
  - bot identity, when applicable
  - private/public sharing state
```

The Telegram identifiers locate bytes. They do not grant access. Django must
authorize every request before contacting Telegram.

## The Original Problem

The old user-client download function called Telethon like this conceptually:

```python
content = await client.download_media(message, file=bytes)
return HttpResponse(content)
```

`file=bytes` tells Telethon to construct the complete file in memory. Django could
not begin the response until that operation finished.

### Memory amplification

One large download consumed memory proportional to the complete file size.
Several concurrent downloads could exceed a container's memory limit and
terminate the process.

### Slow first byte

The browser saw no file data while TeleStore downloaded the complete object from
Telegram.

### Weak interruption recovery

If the user's connection failed near completion, the next attempt began at byte
zero. The server and Telegram repeated work that had already succeeded.

### Inconsistent transports

Bot-backed files were already relayed incrementally with `requests`, while
Telethon-backed files were fully buffered. The two public endpoints also repeated
similar response-building logic.

### Session ownership pressure

TeleStore uses a Telethon SQLite session. A previous hardening step added
exclusive ownership so multiple Django and Celery processes cannot corrupt that
session. Holding this ownership during a large download is safe but serializes
user-client operations on the current host. Horizontal concurrency is deliberately
deferred to the shared coordination work in item 7.

## Goals And Non-Goals

### Goals

1. Keep server memory bounded as file size increases.
2. Send the first bytes as soon as Telegram supplies them.
3. Resume interrupted downloads using standard HTTP byte ranges.
4. Preserve all existing download and view URLs.
5. Preserve private, public and expiring-link authorization.
6. Keep dangerous content sandboxed and downloaded as an attachment.
7. Release Telegram resources when the client disconnects.
8. Keep the Python SDK's original behavior while adding opt-in resumption.
9. Work under TeleStore's current WSGI deployment.

### Non-goals for this item

- Multiple hosts sharing one Telegram user session.
- A separately deployed Telegram User Gateway.
- Multiple Telegram user accounts.
- CDN or object-storage download offload.
- Multiple HTTP ranges in one response.
- Live termination of a stream that began before a share link was revoked.

Those concerns belong to item 7 or later capacity work.

## Architecture Decision

The current implementation uses a bounded asynchronous-to-synchronous bridge.

Telethon exposes an asynchronous download iterator. TeleStore currently runs
Django under WSGI, whose streaming response consumes a synchronous iterator. The
bridge lets both models cooperate without changing deployment architecture now.

```text
                    background thread
                    and event loop
                          |
Telegram <-> Telethon -> bounded queue -> StreamingHttpResponse -> client
                          |
                   maximum two chunks
```

The bridge performs Telegram work in one background thread with its own event
loop. It places downloaded chunks into a queue with capacity two. Django removes
chunks from that queue as the client accepts data.

This is a deep module: callers ask for a stream with a message, channel, total
size, offset and optional length. Event-loop ownership, buffering, cancellation,
Telethon connection cleanup and session-lock release stay inside the module.

## Backpressure In Plain Language

Imagine two trays between a kitchen and a server. The kitchen may prepare food
only while a tray is available. If the customer eats slowly, both trays fill and
the kitchen pauses instead of filling the room with meals.

The queue is those two trays:

1. Telethon downloads one chunk.
2. It places that chunk in the queue.
3. Django sends a queued chunk to the browser.
4. If the browser is slow, the queue fills.
5. Telethon waits instead of downloading the remainder into memory.

File size therefore no longer determines application buffer size.

## Request Workflow

### Private owner request

```text
1. Browser or SDK sends GET /files/download/<file_id>/.
2. Django authenticates the session or x-api-key.
3. Django loads StoredFile and verifies ownership.
4. Django parses an optional Range header.
5. Django chooses bot or user-client transport.
6. Telegram streaming starts.
7. Django sends chunks to the client with backpressure.
8. The stream closes and provider resources are released.
```

### Public request

A public file without an expiry may use its plain share URL. A public file with
an expiry requires the signed URL. Django verifies file identity, operation type,
stored sharing state and expiry before opening Telegram.

Knowing `file_id`, channel ID or message ID is not sufficient authorization.

### View request

The view endpoint uses the same streaming path. Known safe image and plain-text
types may display inline. Active or dangerous types remain attachments, including
partial responses.

## HTTP Range Contract

TeleStore supports one byte range per request.

Examples:

```http
Range: bytes=1048576-
Range: bytes=0-524287
Range: bytes=-1048576
```

A successful partial response contains:

```http
HTTP/1.1 206 Partial Content
Accept-Ranges: bytes
Content-Range: bytes 1048576-2097151/2097152
Content-Length: 1048576
```

Invalid, reversed, multiple or out-of-bounds ranges return:

```http
HTTP/1.1 416 Range Not Satisfiable
Content-Range: bytes */2097152
```

The invalid request is rejected before Telegram is contacted.

For bot-backed content, TeleStore forwards the requested range to Telegram and
requires an exact `206` and matching `Content-Range`. An incorrect provider
response is rejected rather than appended to a partial file and silently
corrupting it.

For user-client content, TeleStore starts Telethon's iterator at the requested
offset and stops after the requested number of bytes.

## Python SDK Behavior

The existing calls remain valid:

```python
data = client.download(file_id)
path = client.download(file_id, destination="downloads/report.pdf")
```

Downloading into memory still returns `bytes`; callers explicitly requesting
that behavior accept the memory cost on their own machine.

Disk downloads remain atomic. TeleStore writes a temporary file and replaces the
destination only after completion. An interrupted ordinary download does not
damage an existing destination.

Resumption is opt-in:

```python
path = client.download(
    file_id,
    destination="downloads/archive.zip",
    resume=True,
)
```

The SDK uses `downloads/archive.zip.part`:

1. If no partial file exists, it starts at byte zero.
2. If a partial file exists, its size becomes the next requested offset.
3. The SDK requires a matching server `Content-Range` before appending.
4. If the server ignores the range and returns a complete `200`, the SDK safely
   restarts the partial file from zero.
5. If the server confirms the partial file already has the complete length, the
   SDK finalizes it without downloading again.
6. Interrupted resumable downloads keep the `.part` file.
7. Successful downloads atomically rename `.part` to the destination.

`resume=True` requires a destination because in-memory bytes do not survive a
process or network interruption.

## Cancellation And Cleanup

Django registers the stream object's `close()` operation. When response
consumption stops:

1. The stop flag is set.
2. The producer stops placing new chunks in the queue.
3. Telethon's iterator exits.
4. The Telegram client disconnects.
5. The exclusive user-session lock is released.

The queue insertion uses short bounded waits so the producer cannot remain stuck
forever trying to write to a full queue after the browser disappears.

## Failure Model

| Failure | Behavior | Data integrity |
| --- | --- | --- |
| Unauthorized request | Return 403 before Telegram access | No bytes exposed |
| Invalid range | Return 416 before Telegram access | Partial file unchanged |
| Missing Telegram message | Fail before response streaming starts | No false success |
| Provider unavailable at startup | Return a sanitized server error | No provider detail leaked |
| Provider fails mid-stream | Connection ends | Client retains valid prefix and may resume |
| Browser disconnects | Cancel provider iteration and release session | Stored file unchanged |
| SDK interruption | Preserve `.part` only in resume mode | Final destination unchanged |
| Provider ignores resume range | SDK restarts temporary content at zero | No duplicate-byte corruption |
| Incorrect provider range | Reject the response | No unsafe append |

HTTP cannot replace a response status after body bytes have already been sent.
For that reason a mid-stream provider failure closes the connection. Resumption
is a new request beginning at the confirmed local byte count.

## Security Model

### Authorization first

Access checks run before range parsing opens a provider connection. Private files
require the owner session or an API key belonging to the owner. Public access
still depends on the database sharing state, and expiring access requires a valid
signed token for the requested operation.

### Credential isolation

The client receives no bot token, Telethon session, Telegram channel ID, Telegram
message ID or internal storage URL. Django remains the only public storage access
point.

### Browser-content isolation

Responses retain:

- `Cache-Control: private, no-store`
- `X-Content-Type-Options: nosniff`
- A restrictive sandbox Content Security Policy
- Sanitized `Content-Disposition`
- Attachment behavior for unsafe active content

The same policy applies to `200` and `206` responses.

### Error isolation

Provider exceptions are not returned verbatim to users. The server reports a
generic retrieval failure while internal logs retain categorized diagnostic
information without credentials.

### Link expiry and revocation

Expiry and revocation are evaluated when each HTTP request begins. An already
established stream normally continues. A later resume request is denied if the
link has expired or been revoked. This avoids intentionally corrupting active
downloads while ensuring no new access begins.

## Resilience Model

### Constant buffering

The queue holds at most two chunks. With the default 512 KiB chunk size, queued
file data is approximately 1 MiB per active Telethon stream, plus protocol and
framework overhead.

This is a design estimate, not a measured whole-process memory guarantee. A live
capacity test is still required before publishing performance claims.

### Startup handshake

The stream waits for Telegram channel and message resolution before Django
returns the streaming response. Missing media and authorization failures are
therefore ordinary pre-response failures rather than broken successful downloads.

### Crash behavior

A process crash interrupts the active transfer but does not alter StoredFile.
The operating system releases the session lock. A browser or SDK can reconnect;
the SDK resumes through a byte range when requested.

### Current serialization

The present item 8 lock allows one Telethon user-client operation at a time on
the host. This favors correctness over throughput. Bot-backed downloads remain
independent.

Item 7 will replace this local coordination with a dedicated long-lived user
gateway and explicit concurrency/fairness controls when horizontal scaling is
addressed.

## Configuration

All new settings have defaults. No `.env` change is required for development.

Optional settings:

```env
TELEGRAM_USER_SESSION_LOCK_TIMEOUT=600
TELEGRAM_DOWNLOAD_CHUNK_SIZE=524288
TELEGRAM_DOWNLOAD_START_TIMEOUT=30
TELEGRAM_DOWNLOAD_IDLE_TIMEOUT_SECONDS=120
```

`TELEGRAM_USER_SESSION_LOCK_TIMEOUT` is how long an operation may wait for the
single user session. `TELEGRAM_DOWNLOAD_CHUNK_SIZE` controls provider chunk size.
`TELEGRAM_DOWNLOAD_START_TIMEOUT` limits the pre-stream setup wait.
`TELEGRAM_DOWNLOAD_IDLE_TIMEOUT_SECONDS` limits how long a reader waits for the next chunk or end of the stream. When that deadline expires, the application cancels the provider stream and ends the incomplete response. If Telegram ends a stream before delivering its declared length, the reader receives an error.

Do not increase chunk size simply to chase throughput. Test memory, latency and
Telegram behavior together.

## Implementation Plan And Result

### Slice 1: stream instead of buffer

Plan: replace the user-client byte return with a bounded iterable and make both
view and download endpoints use `StreamingHttpResponse`.

Result: implemented and covered by behavior tests.

### Slice 2: resumable HTTP contract

Plan: parse one standard byte range, reject invalid ranges before provider access,
and return correct `206`, `416`, `Content-Range` and `Content-Length` values.

Result: implemented for bot and user-client routes.

### Slice 3: cancellation and cleanup

Plan: propagate stream closure into the producer and always disconnect Telethon,
which also releases item 8's session ownership lock.

Result: implemented and tested.

### Slice 4: SDK recovery

Plan: retain the existing atomic download and add `resume=True` using validated
range responses and a stable `.part` file.

Result: implemented without breaking the existing method contract.

### Slice 5: regression verification

Plan: run backend, SDK and frontend quality gates without live Telegram access.

Result at implementation time:

- Django system check passed.
- 157 backend tests passed.
- 59 Python SDK tests passed.
- Frontend TypeScript check passed.
- Frontend lint passed.
- 2 frontend behavior tests passed.
- Production frontend build completed with 101 transformed modules.

These are test counts and build observations, not production performance metrics.

## Important Code Locations

- `core/telegram_utils.py`: session ownership and bounded Telethon stream bridge.
- `files/downloads.py`: single byte-range parser and range model.
- `files/views.py`: authorization and shared provider response construction.
- `sdk/python/telestore/client.py`: atomic and resumable SDK download.
- `tests/core/test_download_stream.py`: producer, failure and cancellation tests.
- `tests/files/test_download_ranges.py`: range parsing tests.
- `tests/files/test_download.py`: endpoint streaming and range behavior tests.
- `sdk/python/tests/test_review_sdk.py`: SDK recovery tests.

## Operational Runbook

### Before deployment

1. Apply the secret-rotation procedure separately.
2. Confirm `TELEGRAM_SESSION_DIR` is persistent and writable by only the owner
   process identity.
3. Start with default chunk and timeout settings.
4. Test a disposable private file through owner, API-key and public-link routes.
5. Test interruption and `resume=True` from a different network if possible.
6. Observe process memory during a controlled large download.
7. Confirm unsafe HTML remains an attachment under a partial response.

### Monitoring signals

Monitor:

- Download starts and completions.
- Bytes streamed and duration.
- Client cancellation.
- Startup failures and missing Telegram messages.
- Session-lock wait and timeout frequency.
- Process memory and worker count.
- `206` and `416` response rates.
- Telegram reconnect and flood-limit behavior.

No throughput or memory target should be advertised until these are measured in
the intended production environment.

### Rollback

The public API did not change, but reverting to the old buffered path is unsafe
for large production files. If streaming fails after deployment, temporarily
disable the affected large-download route with a clear `503` while preserving
StoredFile metadata, then diagnose. Do not silently restore full-file buffering
for multi-gigabyte content.

## What Item 7 Will Add Later

This implementation deliberately solves vertical correctness on one host. Item 7
will address horizontal scale:

```text
Multiple Django instances
          |
          v
private Telegram User Gateway
          |
  one long-lived Telethon owner
          |
 bounded upload/download concurrency
```

That phase should add fair queues, separate upload/download/mutation capacity,
gateway health, reconnect policy, distributed job claims and possibly multiple
independent Telegram accounts. Each account must have its own session file and
provider identity. Several clients must never share one session file.

The current stream interface is designed to move behind that gateway without
changing browser URLs or SDK methods.

## Remaining Limitations

- Telethon operations are serialized on the current host.
- Live provider integration and capacity testing are not part of ordinary CI.
- Bot range support must be validated against the intended hosted or local Bot
  API deployment.
- Mid-stream HTTP errors can only close the stream; they cannot replace an
  already-started response with JSON.
- `download()` without a destination intentionally returns complete bytes.
- Active streams are not forcibly terminated when a share setting changes.
- Telegram remains an external availability dependency.
- Backup and recovery are separate work and are not solved by download streaming.

## Final Mental Model

Before:

```text
Telegram -> whole file in server RAM -> user
```

After:

```text
Telegram -> one chunk -> bounded queue -> user
```

If the user slows down, Telegram reading slows down. If the connection breaks,
the SDK keeps a valid partial file and asks for the missing range. Django still
controls every access decision, and the Telegram session is released when the
stream ends.

That is the core achievement of item 9: large downloads are now treated as a
controlled flow of bytes, not a single giant in-memory object.
