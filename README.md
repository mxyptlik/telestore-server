# TeleStore

![TeleStore](frontend/public/brand/logo-wordmark.svg)

**What if you could drag a photo into a browser, retrieve it from Python, and let Telegram hold the bytes?**

TeleStore is a self-hosted file manager, HTTP API and Python client built around that question. Every file gets a stable ID. The web app and your code use that same ID, even if the file spans multiple Telegram messages or you restore it from the bin.

[Website](https://mxyptlik.github.io/telestore-server/) · [Interactive SDK docs](https://mxyptlik.github.io/telestore-server/docs/client-library/) · **[Python SDK on GitHub](https://github.com/mxyptlik/telestore-python)** · [PyPI](https://pypi.org/project/telestore/) · [Try it locally](#try-the-web-app) · [Self-host](docs/guides/SELF_HOSTING.md) · [MIT](LICENSE)

> The public site is a static showcase and documentation library. For real transfers, run your own server and use its URL and API key. The [local preview](#try-the-web-app) lets you explore both the customer and owner screens without connecting to Telegram.

## Two ways to share the same file

**In the browser**, drop a file or a folder into My files. Once storage is confirmed, open a file, create a share link and copy it. Set an expiry or revoke it when you're done.

**In Python**, install [`telestore`](https://github.com/mxyptlik/telestore-python) with `python -m pip install telestore`. On a configured client, the same operation looks like this.

```python
photo = client.upload("Alpine escape.jpg")
link = client.share(photo.file_id, expires_in_seconds=3600)
print(link["share_view_url"])
```

If you already uploaded the photo in your browser, copy its ID from the file details and pass that to `client.share()` instead. [Set up a client](#use-the-python-sdk) · [Read the API reference](https://mxyptlik.github.io/telestore-server/docs/client-library/?topic=reference)

## What you can do

| Area | Features |
|---|---|
| File manager | Drag and drop multiple files, upload a folder with its hierarchy intact, nest folders, rename, move, star and bulk-trash files. Browse My files, Recent, Starred and Shared links in grid or list view. Search by name, filter by type and sort by date or name. |
| Transfers | Follow progress, speed and time remaining in the upload tray. Pause, resume, discard or retry. After a refresh, select the same source to continue an interrupted upload. The tray distinguishes sending bytes from saving them to storage. |
| File details | Inspect size and type, copy a stable ID, preview JPEG, PNG, GIF and WebP images, open plain text and download the original. Video, audio and PDFs download. |
| Sharing and recovery | Files start private. Public view and download links support expiry and revocation. Trashing a file cuts off access. Restore returns it privately to its folder. The default recovery window is 60 days. Permanent purge has a separate policy switch and deadline. |
| Account | Password sign-in, optional configured Google sign-in, email password resets, profile edits, password changes, active session revocation and named API keys. Choose light, dark or system theme and reduced motion. Keyboard navigation and narrow layouts are supported. |
| Usage | See active file count and bytes, storage by type, 30 days of additions and recent files. Trash is excluded from active totals. |
| Developer tools | Use the HTTP endpoints or [Python package](https://github.com/mxyptlik/telestore-python). Upload paths, streams, bytes, text, JSON, images or URLs. Submit background work, poll status, resume transfers, page through IDs, share, revoke, recover and manage replicas. Typed errors carry recovery information where available. |
| Owner console | Superusers can inspect accounts, signups, storage, uploads, downloads, traffic, queue heartbeats and incidents at `/owner/`. Review failed transfers, retry eligible work, initiate backups and inspect outcomes. Missing measurements remain distinct from zero. |

## How the system fits together

```mermaid
flowchart TD
    B[React web app] -->|Session and CSRF| D[Django]
    C[Python SDK or HTTP client] -->|API key| D
    L[Shared link] -->|Check access and expiry| D
    D <--> DB[(PostgreSQL or SQLite)]
    D --> S[Private staging and resumable receipts]
    D --> Q[Redis and Celery]
    T[Celery Beat] --> Q
    Q --> W[General worker]
    Q --> U[Telegram session worker]
    S --> W
    S --> U
    W --> A[Bot API]
    U --> M[Telethon transfer login]
    A --> P[Telegram channels]
    M --> P
    D --> R[Authorized streaming reads]
    R --> P
    P --> K[Configured backup channels]
```

Django owns identity, file metadata, share policy, jobs and audit history. In the data model a `DiningRoom` groups users and the channels used for storage. TeleStore maps a file ID to channel and message references. A browser never needs the server’s Telegram session. The database is essential to interpreting those messages.

### From an HTTP request to a stored file

1. **Admit the upload.** The server checks ownership, feature policy, size, available staging space and capacity. Small uploads can use the Bot API. The default routing threshold is 20 MiB. Larger transfers use a dedicated Telethon session. A separately deployed Local Bot API gateway is optional.
2. **Record the bytes.** A resumable receipt tracks which ranges are durable. The client can reconnect, inspect progress and reuse its request ID. Repeating an accepted chunk is safe. Partial overlaps are rejected and in-flight conflicts carry retry guidance. Older clients can keep sending sequential chunks.
3. **Adapt to the connection.** Parallel clients start with two chunks, grow while throughput improves, shrink under pressure and respect the server cap and retry delays. The browser and SDK source have independent controllers. [Protocol and tuning](docs/guides/UPLOAD_CONFIGURATION_GUIDE.md)
4. **Dispatch durable work.** Private filesystem or S3-compatible staging, persisted jobs and attempts, a transactional outbox, leases, scheduling fairness and bounded concurrency keep a transient worker outage from erasing the record of a transfer. The general and Telegram-session queues have separate workers.
5. **Resolve uncertain sends.** A worker can lose Telegram’s reply after Telegram accepted a document. TeleStore records send intent, looks for the operation marker and checks the channel and size before deciding whether to complete the existing job. Ambiguous outcomes can be held for reconciliation. Confirmed failures and flood waits follow retry policy.
6. **Publish and read.** An accepted request is distinct from a confirmed provider message and a completed file. Reads check ownership or the current share before streaming. A single HTTP range can span stored parts. The SDK can resume into a partial file and replace the destination after the expected length arrives.

### Two Telegram logins, one account

A long download used to contend with uploads, backups and deletes for the same session file. The optional [download login](core/download_login.py) gives the web process a second authorized session on **the same Telegram account**. It shares a connection across concurrent downloads on its own event loop. The transfer worker keeps the original login.

Each session file still has one owner. A file lock, borrower count and idle-close checks protect that boundary. If the extra session is missing, busy or rejected, TeleStore reports it and falls back to the transfer path. Transient connection drops can be retried. This feature is off by default. The [session model](specs/session/DownloadLogin.tla), [tests](tests/core/test_download_login.py) and [comparison drill](tools/live_transfer/download_login_drill.py) cover the design. A live speed gain remains unverified.

### Recovery, access and operations

- **Identity and access.** Browser mutations use session and CSRF checks. API keys are displayed once and stored as hashes with masked metadata. Server-side ownership checks, feature switches and share expiry apply independently. Risky active content is restricted for inline views. [Permissions](docs/development/PERMISSIONS.md) · [Feature switches](docs/guides/FEATURE_FLAGS.md) · [Security policy](SECURITY.md)
- **File replicas.** The original stays in its primary channel. Backup runs copy to configured destinations, record verification and per-file outcomes, and can report partial success. Operators can reconcile uncertain copies and preview scoped recovery. Replica removal protects the last verified copy. Automatic replication needs configuration. [Recovery guide](docs/guides/BACKUP_RECOVERY.md)
- **Database recovery.** SQLite snapshots and PostgreSQL dumps have a separate encrypted backup path using AES-256-GCM, with optional S3-compatible storage. Keep the recovery key outside the backup. A metadata snapshot and a Telegram replica solve different failures. Telegram holds file content, so consider the provider trust boundary before uploading sensitive material.
- **Operations.** Health probes, worker heartbeats, audit events, incident tracking, optional alert delivery, read-only channel monitoring and scheduled invariant checks expose failures. Channel promotion remains manual. Operators can reconcile receipts and check references before purging abandoned parts. [Incident guide](docs/guides/INCIDENTS.md) · [Management commands](docs/development/REPOSITORY_LAYOUT.md)
- **Deployment.** The single-host Docker configuration runs a web process, general worker, Telegram-session worker and Beat scheduler with a persistent volume, PostgreSQL and Redis. Keep the session files private and avoid sharing one live session across replicas. [Deployment topology](docs/guides/RAILWAY.md) · [Full system design and API catalog](docs/architecture/SYSTEM_DESIGN.md)

### A few details worth exploring in the source

| Problem | Implementation |
|---|---|
| Has this file already been uploaded? | An optional [duplicate check](files/dedup.py) looks up a digest and size within the caller's scope. Browser and API routes are separate. When an expected SHA-256 is supplied, finalization checks the uploaded bytes. Content matching is distinct from retrying one request with the same idempotency key. |
| What if a response disappears? | The [HTTP routes](files/urls.py) expose resumable creation, chunk writes and completion, task and job status, request-ID lookup and retry. The client can recover a known receipt before starting more work. |
| Can an operator fix one part? | The [owner panel](frontend/src/pages/OwnerPartRetryPanel.tsx) identifies a parked part and its failure reason. The [operations API](operations/urls.py) separates preview from execution, tracks command receipts and exposes the audit log. Operators can retry eligible parts without repeating the whole upload. |
| What happens to an unreferenced message? | Part cleanup claims an orphan record and rechecks references from files, parts, replicas and active transfers before attempting deletion. The [part rules](docs/evaluation/ledger/parts.yaml) document the safety checks. |
| Can I diagnose a deployment? | [Management commands](core/management/commands/) cover empty-launch checks, account email checks, bot setup and channel membership, interrupted room provisioning, job requeueing, receipt reconciliation, recovery and invariant checks. Repeated alerts for the same upload failure are grouped. Optional Telegram delivery is separate from recording the incident. |

To set up the optional read path on your own deployment, run `python manage.py telegram_download_login` interactively, then `python manage.py telegram_download_login --check`. Enable `FEATURE_DOWNLOAD_LOGIN=True` only after authorizing the second session. Keep both session files out of source control. The [example environment](.env.example) lists the switches and idle timeout.

## File size limits

A standard deployment accepts files up to 2,000 mebibytes (2,097,152,000 bytes, about 2.10 gigabytes). The single-message client ceiling is 2 gibibytes (2,147,483,648 bytes, about 2.15 gigabytes). The default is lower because standard Telegram accounts have a provider part-count limit. Operators can configure a smaller limit.

The staging stack transferred and downloaded two concurrent 2 gibibyte files with a simulated Telegram provider. Live Telegram delivery at the default maximum still requires hosted verification.

### Big files (Stage 2, off by default)

With the `split_uploads` feature flag on (`FEATURE_SPLIT_UPLOADS=True`), files larger than one Telegram message are stored as several parts (1 GiB each by default) and reassembled on download, including range requests across part boundaries. `UPLOAD_MAX_FILE_BYTES` may then go above 2 GiB (50 GiB is the suggested value, 1 TiB the hard ceiling). Staging disk per upload stays bounded by the part window (2 parts by default), not by the file size. Existing files are unaffected: they become one-part files and are read exactly as before. The web app uses parts automatically for accounts the server enables. The SDK source supports `upload_resumable(..., split=True)` but the 0.2.3 release does not. See the [upload configuration guide](docs/guides/UPLOAD_CONFIGURATION_GUIDE.md#big-files-storing-one-file-in-several-parts-stage-2), [big-files rollout](docs/guides/BIG_FILES_ROLLOUT.md), [ledger](docs/evaluation/ledger/parts.yaml) and [TLA+ model](specs/upload/README.md). A [live drill](docs/evaluation/RESULTS.md) verified three small parts. Full-size production rollout remains a separate check.

## How TeleStore evolved

| Milestone | What changed |
|---|---|
| [Django foundation](https://github.com/mxyptlik/telestore-server/commit/7c8d490) | Accounts, storage groups, channels, bot and user-client transports, file references and an HTTP interface grew into an application with a separate customer experience and operator tools. The public history starts with an import. [Credits](#project-credits-and-maintainers) |
| [One web client](docs/development/FRONTEND.md) | React, TypeScript and Vite replaced the earlier UI paths. The landing page, developer hub, task-based documentation, storage views, usage reports, account settings and owner console share the same design and routes. |
| [Durability and recovery](docs/planning/revamp/DURABILITY-CASES.md) | Staged uploads, provider receipts, worker restart recovery, duplicate suppression, disk reserves, outage probes, reversible deletes, replica verification and encrypted database snapshots addressed failure modes beyond a successful upload. |
| [Resumable API and deployment](https://github.com/mxyptlik/telestore-server/commit/b735e29) | The single-host deployment brought both queues and the scheduler together. SDK releases added recovery across interrupted HTTP requests. [Python releases](https://github.com/mxyptlik/telestore-python/releases) |
| [Parallel transfers and split files](https://github.com/mxyptlik/telestore-server/pull/2) | Stage 1 accepts out-of-order chunks of one upload. Stage 2 groups bytes into separately stored Telegram messages with bounded temporary storage. Both have explicit failure rules and evaluation checks. |
| [Transport performance](https://github.com/mxyptlik/telestore-server/pull/3) | The real Telegram drill exposed slow Python encryption. Adding `cryptg` accelerated the tested Telethon path. |
| [Separate download login](https://github.com/mxyptlik/telestore-server/pull/4) and [connection recovery](https://github.com/mxyptlik/telestore-server/pull/5) | An optional second login isolates large reads from transfer work. Shared readers wake on available data and transient disconnects have a retry path. |

## What has actually been tested

The [evaluation log](docs/evaluation/RESULTS.md) separates observations on real Telegram, automated tests against substitutes and properties checked in bounded models.

- **Live split-file drill.** A 24,117,255-byte file became three Telegram messages. Whole-file downloads and reads over both boundaries matched the original. The drill injected a lost reply, a missing send and a duplicate send, then checked trash, restore and scoped deletion. All nine checks passed. This was a controlled laptop run with small parts and direct task calls.
- **A bottleneck measured.** On the same second network, the recorded 24 MB transfer went from 136 to 49 seconds up and 218 to 24 seconds down with `cryptg`. Each configuration ran once. These numbers describe the experiment only.
- **Regression and fault tests.** The recorded download-login run had 851 passing backend and SDK tests and 15 skips on Windows with SQLite. All five deliberately introduced login faults were detected. Other suites cover client compatibility, retries, access boundaries, byte ranges, concurrent writes and crash recovery.
- **Design checks.** [TLA+ models](specs/README.md) exercise bounded interleavings. [Rule ledgers](docs/evaluation/ledger/), property tests, state machines, mutation tests, crash injection and scheduled database monitors check different parts of the implementation. [How to reproduce the checks](docs/evaluation/HOW-TO.md) · [Open evaluation work](docs/evaluation/BACKLOG.md)
- **Limits.** A live maximum-size upload, full-scale split-file rollout and real-world two-login comparison need separate evidence. Use the [manual test checklist](docs/guides/LOCAL_TESTING.md) before relying on a deployment.

## Try the web app

The isolated preview uses generated accounts and metadata. It needs no Telegram account, Redis or external database. Provider traffic is blocked, so it cannot complete real Telegram uploads or downloads.

Requirements are **Python 3.11**, **Node.js 22.12 or later**, and npm. These match the repository's reference build.

```bash
git clone https://github.com/mxyptlik/telestore-server.git
cd telestore-server
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip install -e "./sdk/python[dev]"
cd frontend
npm ci
npm run build
cd ..
python tools/run_build_preview.py
```

On Windows Git Bash, replace virtualenv creation/activation with:

```bash
py -3.11 -m venv .venv
source .venv/Scripts/activate
```

Open [the landing page](http://127.0.0.1:8010/landing/). Sign in with either fixture account:

| Account | Email | Password |
|---|---|---|
| Customer | `alex@example.invalid` | `LocalPreview!2026` |
| Owner | `owner@example.invalid` | `LocalPreview!2026` |

These accounts exist only in the local preview database. The launcher binds to loopback and must not be used as a public deployment.

## Run with real storage

Follow the [self-hosting guide](docs/guides/SELF_HOSTING.md). You need Telegram application credentials, a dedicated Telegram user account, a bot, a database and Redis. Real transfers also require both Celery worker queues and Celery Beat.

```text
Web app / Python SDK
          |
       Django -------- Database: accounts, metadata, jobs and telemetry
          |
    Redis + Celery ---- Private staging / upload receipts
          |
    Telegram transports
          |
    Primary and backup channels
```

The hosted Bot API is the default. A Local Bot API gateway is a separate optional service. Telegram remains the storage provider in either mode. File replicas and database backups are separate recovery mechanisms.

Linux is the reference deployment environment. Windows is supported for local development. See [upload configuration](docs/guides/UPLOAD_CONFIGURATION_GUIDE.md), [backup/recovery](docs/guides/BACKUP_RECOVERY.md) and [password-reset email setup](docs/guides/PASSWORD_RECOVERY.md).

## Use the Python SDK

Install the current release from [PyPI](https://pypi.org/project/telestore/) (0.2.3):

```bash
python -m pip install telestore
```

Create an API key under **API keys** in the web app.

Set your deployment URL and API key in your process environment, then:

```python
import os
from telestore import TeleStoreClient

with TeleStoreClient(
    api_key=os.environ["TELESTORE_API_KEY"],
    base_url=os.environ["TELESTORE_BASE_URL"],
) as client:
    uploaded = client.upload("report.pdf")
    client.download(uploaded.file_id, destination="saved-report.pdf")
```

Files are private by default. The [standalone SDK repository](https://github.com/mxyptlik/telestore-python) and [in-tree SDK README](sdk/python/README.md), together with the in-app `/docs/` pages, cover resumable and background uploads, sharing, streaming downloads, recovery, error handling and the full method reference. The server checkout includes the SDK and its tests for contract verification. The [SDK 0.2.3 release](https://github.com/mxyptlik/telestore-python/releases/tag/v0.2.3) provides a wheel, source archive and SHA-256 checksums.

## Build the public website

Run `npm ci` and `npm run build:pages` in `frontend/`. The output in `dist-pages/` is served from the root of the `gh-pages` branch under `/telestore-server/`. Publish the contents of that directory, including `.nojekyll`, when the public pages change. This build uses the same landing, developer and documentation components without starting the authenticated application. It needs no Telegram session, API credentials or running Django server.

For a fork with a different repository name, adjust the base path in [build-pages.mjs](frontend/build-pages.mjs). The ordinary `npm run build` still targets Django.

## Repository layout

| Directory | Contents |
|---|---|
| `TeleStore/` | Django settings, root URLs and Celery configuration |
| `authentication/`, `core/`, `files/`, `operations/` | Backend applications |
| `frontend/src/` | React application |
| `tests/` | Backend tests grouped by application |
| `frontend/tests/` | Frontend tests |
| `sdk/python/` | Python package, SDK tests and examples |
| `docs/` | Guides, architecture, development references and plans |
| `tools/` | Development utilities |

See [layout and maintenance commands](docs/development/REPOSITORY_LAYOUT.md) for details.

## Test

With the development dependencies installed:

```bash
python -m pytest -q
python manage.py check --settings=TeleStore.settings_test
python manage.py makemigrations --check --dry-run --settings=TeleStore.settings_test
cd frontend
npm test
npm run type-check
npm run lint
npm run build
```

The root Python suite uses isolated test settings and blocks external network connections. Provider integration tests require a separately configured environment. Passing offline tests does not verify live Telegram delivery.

## Contribute

Bug reports, documentation improvements and focused pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) for setup, test conventions and review expectations. Use this repository's [issue tracker](https://github.com/mxyptlik/telestore-server/issues). Never include credentials, session files or customer content in reports.

## Project credits and maintainers

- [mxyptlik](https://github.com/mxyptlik) conceived TeleStore and developed the initial foundation into its current product.
- [Bayode (TSavage101)](https://github.com/TSavage101) wrote the initial Django implementation.

Both maintain the project and review community contributions.

## License

[MIT](LICENSE). Bundled Geist fonts retain their separate [SIL Open Font Licences](frontend/public/fonts/README.md). Dependencies retain their respective licences. TeleStore is an independent project and is not affiliated with Telegram.
