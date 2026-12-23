# Live Telegram upload matrix

Run these scripts from the TeleStore repository directory (the one containing
`manage.py`). They require Python 3.10+, Docker Desktop with Linux containers,
the private `.env` with your Telegram credentials, and a previously authorized
Telegram session. Stop other processes using that session first. Each drill
copies the session into an isolated temporary directory, creates generated files,
uses a fresh database when applicable, and creates a dedicated private Telegram
channel. Production settings, existing databases and existing S3 accounts are
untouched.

## List and run the matrix

```powershell
python tools/live_transfer/run.py matrix --dry-run
python tools/live_transfer/run.py matrix --size-bytes 65536 --hours 0.1
python tools/live_transfer/run.py matrix
```

The matrix has 21 cases. Each cell in the table expands to single-bot,
multi-bot pool and Telegram user-session coverage.

| Interface and protocol | Local filesystem → Telegram | S3-compatible → Telegram |
| --- | --- | --- |
| Python SDK resumable | `filesystem-resumable` | `s3-resumable` |
| Python SDK multipart | `filesystem-multipart` | `s3-multipart` |
| Browser session/CSRF resumable | `ui-filesystem-resumable` | `ui-s3-resumable` |

The three additional cases exercise the immediate relay API with one bot, the
bot pool, and the intentional user-session fallback when no bots are available.
The browser cases use the web client's actual authenticated HTTP endpoints
and chunk/receipt contract. They do not drive React or a browser UI; a separate
browser automation test is needed for visual and JavaScript behavior.

The `direct` path is an additional standalone diagnostic of the application-owned
Telethon transport. It bypasses the web server, database, and staging backend.
It is distinct from the immediate relay API.

## Run one case

```powershell
python tools/live_transfer/run.py filesystem-resumable --transport session
python tools/live_transfer/run.py filesystem-multipart --transport single-bot
python tools/live_transfer/run.py ui-s3-resumable --transport pool
python tools/live_transfer/run.py immediate-relay --transport single-bot
python tools/live_transfer/run.py immediate-relay --transport pool
python tools/live_transfer/run.py immediate-relay --transport session
python tools/live_transfer/run.py direct
```

The `--transport auto` default follows the normal file-size routing boundary
for the staging paths. The explicit `session` choice temporarily sets the
test-only routing threshold to one byte to exercise Telethon even on smoke-test
files. Immediate relay uses the actual API with `?direct=true`, no idempotency
header, and `UPLOAD_DIRECT_ENABLED=True` only in its disposable deployment.
It must return a stored file without creating a durable upload job. The
session fallback case deliberately creates no active bots.

Normal bot cases use 4 MiB by default and enforce the standard 20 MiB bot
threshold configured for these tests. Immediate relay is limited to 5 MiB.
User-session cases default to 2,097,152,000 bytes (2,000 mebibytes, about 2.10 GB).
Choose `--size-bytes 2000000000` for exactly two billion bytes in a session
case. Do not apply a full-size override to the complete matrix, as the
bot and immediate-relay cases have lower limits.

The hosted Telegram Bot API is used for bot cases. A self-hosted Local Bot API
gateway, including its file-URI mode, needs a separate configured deployment
and is outside this local hosted-bot matrix. S3 cases use an isolated local
MinIO bucket with the real S3 API; use `--minio-image` to select an image tag.

## Supply a genuine bot pool

Put multiple private bot tokens in `TELEGRAM_BOT_TOKENS` in your existing
`.env`, comma-separated, for example:

```dotenv
TELEGRAM_BOT_TOKENS=<second-bot-token>,<third-bot-token>
```

The runner includes the primary `TELEGRAM_BOT_TOKEN` and requires at least two
distinct real bots. Pool cases send two files and verify that the stored
records name two distinct bot IDs and Telegram holds exactly two documents.
A missing second token is reported as skipped in the summary; it is never
counted as passed. Each bot must be permitted to join the private test channel.

## Verification and results

Resumable modes deliberately discard or look up the first acknowledged chunk
to exercise recovery. Browser cases repeat completion and require the same
task ID; SDK cases check request-key recovery. Every path verifies actual
provider document identity, byte count and download SHA-256, along with
stored-file metadata and expected staging/transport for applicable cases.
The pool variant verifies actual distribution across both bots.

Each case prints its own run directory. `result.json` contains its outcome,
size, transport, checksum, duration and cleanup status. The matrix prints a
separate summary directory containing `results.json`. Transfer failures
with successful cleanup allow the matrix to continue, but incomplete cleanup
stops the matrix. The full default matrix can take many hours.

The runner checks disk capacity, and the default operation budget is 24 hours.
You may interrupt with Ctrl+C; cleanup is attempted. If cleanup fails, retry:

```powershell
python tools/live_transfer/run.py --cleanup "C:/path/to/telestore-live-qa-..."
```

The runner checks the channel title and privacy before deleting it and removes
only its own isolated resources.

Other options:

```powershell
python tools/live_transfer/run.py direct --session "C:/path/to/telestore_session.session"
python tools/live_transfer/run.py filesystem-resumable --no-build
```

Use `--env` to select another private environment file. The first run builds
the local QA image; `--no-build` reuses it on subsequent runs.

## Smoke verification

The following 64 KiB live smoke paths passed with exact SHA-256 download
verification and deletion of their private Telegram test channels:

- Standalone direct Telethon transport.
- SDK filesystem resumable through the hosted bot API (original runner).
- SDK S3 multipart through the hosted bot API (original runner).
- Immediate relay with one genuine bot and no durable job.
- Browser-session filesystem resumable through Telethon, with HEAD recovery
  and repeated completion returning the same job.
- SDK S3 resumable through Telethon after deliberately losing the first chunk
  acknowledgment.
- Immediate relay's user-session fallback, with no active bot and no durable job.

The 21-case plan and configuration assertions passed. The isolated test
configuration now uses a positive one-byte bot threshold for forced session
cases. Full-size cases, the remaining combinations, and multi-bot live results
remain pending. This workstation's environment currently provides one bot token.

## Big files stored in parts

`split_drill.py` checks split uploads against real Telegram without Docker. It sends about 25 MB of
generated data to a new private channel and deletes the channel afterwards. Rehearse it first; the
rehearsal uses a fake Telegram and no network:

```powershell
python tools/live_transfer/split_drill.py --rehearse
python tools/live_transfer/split_drill.py --env .env --session "C:/path/to/telestore_session.session"
```

It covers splitting, joining, ranges, lost replies, restore and permanent delete. It does not cover
gigabyte-sized parts, Celery workers or PostgreSQL.
