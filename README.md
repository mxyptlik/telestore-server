# TeleStore

![TeleStore](frontend/public/brand/logo-wordmark.svg)

**A home for your files, with a Python SDK for your applications.**

[![SDK on PyPI](https://img.shields.io/pypi/v/telestore?label=python%20sdk)](https://pypi.org/project/telestore/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

TeleStore is a self-hostable file-storage service. People use its web app to upload, organize, find, preview, share and restore their files. Developers connect their own products to the same storage through the [`telestore` Python SDK](https://pypi.org/project/telestore/). Deployment owners run it all from a separate console. Django manages accounts, metadata and access control; file contents are stored in Telegram channels that the deployment controls.

[Try it locally](#try-the-web-app) · [Self-host](docs/guides/SELF_HOSTING.md) · [Python SDK](#use-the-python-sdk) · [Documentation](docs/README.md) · [Contribute](CONTRIBUTING.md) · [Issues](https://github.com/mxyptlik/telestore-server/issues)

## What's inside

### The web app, for everyone storing files

A quiet file manager built with React and TypeScript, with light and dark themes and keyboard-accessible controls.

- **Upload** from the browser, with an upload tray, resumable transfers and background processing for large files.
- **Organize** files into folders; rename, move and star them.
- **Find** anything with search, file-type filters, sorting, and grid or list views.
- **Inspect** a file's details, preview images, copy its ID and download it.
- **Share** a file through a revocable public link with optional expiry. Everything is private until you share it.
- **Recover** deleted files from the Recycle Bin within the deployment's recovery window (60 days by default).
- **See your storage** with usage by file type, files added over the last 30 days and recent additions.
- **Manage your account**: profile, password, active sessions, preferences, email password recovery and API keys.

### The Python SDK, for developers

`pip install telestore` gives your application uploads up to 2 GiB, resumable uploads and downloads, background jobs, listing, sharing links, trash recovery and typed errors that keep the IDs needed to resume. The in-app documentation at `/docs/` has a quickstart, task guides and a full method reference. See [Use the Python SDK](#use-the-python-sdk).

### The owner console, for whoever runs the deployment

A separate console at `/owner/`, available only to superusers, shows recorded accounts and signups, storage and upload activity, downloads, application traffic, service heartbeats and open incidents. It can retry failed transfers and start or review database backups. Figures come from collected data, never sample metrics.

### Built for reliability

Uploads move through distinct, recorded states (accepted, confirmed by the provider, stored) and the UI shows the real state. Transfers run on Celery workers with durable staging, so they survive restarts and can be retried without re-uploading. Files can be replicated to backup channels, and database backups are a separate recovery path. See the [system design](docs/architecture/SYSTEM_DESIGN.md), [durability test results](docs/planning/revamp/DURABILITY-CASES.md) and [remaining hosted-release work](docs/planning/revamp/TODO.md#december-16-release-gates).

## File size limits

A standard deployment accepts files up to 2,000 mebibytes (2,097,152,000 bytes, about 2.10 gigabytes). The application's absolute client ceiling is 2 gibibytes (2,147,483,648 bytes, about 2.15 gigabytes). The default is lower because standard Telegram accounts have a provider part-count limit. Operators can configure a smaller limit.

The staging stack transferred and downloaded two concurrent 2 gibibyte files with a simulated Telegram provider. Live Telegram delivery at the default maximum still requires hosted verification.

### Big files (Stage 2, off by default)

With the `split_uploads` feature flag on (`FEATURE_SPLIT_UPLOADS=True`), files larger than one Telegram message are stored as several parts (1 GiB each by default) and reassembled on download, including range requests across part boundaries. `UPLOAD_MAX_FILE_BYTES` may then go above 2 GiB (50 GiB is the suggested value, 1 TiB the hard ceiling). Staging disk per upload stays bounded by the part window (2 parts by default), not by the file size. Existing files are unaffected: they become one-part files and are read exactly as before. The web app uses parts automatically for accounts the server enables; the Python SDK gains `upload_resumable(..., split=True)` in its next release (not in 0.2.3). Settings: [upload configuration guide](docs/guides/UPLOAD_CONFIGURATION_GUIDE.md#big-files-storing-one-file-in-several-parts-stage-2); turning it on safely: [big-files rollout](docs/guides/BIG_FILES_ROLLOUT.md); design rules and their checks: [ledger](docs/evaluation/ledger/parts.yaml) and [TLA+ model](specs/upload/README.md). Live Telegram delivery of a multi-part file has not been verified yet (rollout step 2).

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

The hosted Bot API is the default. A Local Bot API gateway is a separate optional service. Telegram remains the storage provider in either mode; file replicas and database backups are separate recovery mechanisms.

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

Files are private by default. The [SDK README](sdk/python/README.md) and the in-app `/docs/` pages cover resumable and background uploads, sharing, streaming downloads, recovery, error handling and the full method reference. The server checkout includes the SDK and its tests for contract verification. The [SDK 0.2.3 release](https://github.com/mxyptlik/telestore-python/releases/tag/v0.2.3) provides a wheel, source archive and SHA-256 checksums.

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

The root Python suite uses isolated test settings and blocks external network connections. Provider integration tests require a separately configured environment; passing offline tests does not verify live Telegram delivery.

## Contribute

Bug reports, documentation improvements and focused pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) for setup, test conventions and review expectations. Use this repository's [issue tracker](https://github.com/mxyptlik/telestore-server/issues); never include credentials, session files or customer content in reports.

## Project credits and maintainers

- [mxyptlik](https://github.com/mxyptlik) conceived TeleStore and developed the initial foundation into its current product.
- [Bayode (TSavage101)](https://github.com/TSavage101) wrote the initial Django implementation.

Both maintain the project and review community contributions.

## License

[MIT](LICENSE). Bundled Geist fonts retain their separate [SIL Open Font Licences](frontend/public/fonts/README.md). Dependencies retain their respective licences. TeleStore is an independent project and is not affiliated with Telegram.
