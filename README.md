# TeleStore

![TeleStore](frontend/public/brand/logo-wordmark.svg)

A home for your files, with a Python SDK for your applications.

TeleStore is a self-hostable file-storage application. Upload, organize, search, download and share files through the web app, or integrate the same storage capabilities into your product with the SDK. Django manages accounts, metadata and access; Telegram channels hold file contents.

[Get started](#try-the-web-app) · [Self-host](docs/guides/SELF_HOSTING.md) · [Python SDK](https://github.com/mxyptlik/telestore-python) · [Documentation](docs/README.md) · [Contribute](CONTRIBUTING.md) · [Issues](https://github.com/mxyptlik/telestore-server/issues)

## What you can do

- Upload files with resumable browser transfers and background processing.
- Browse, search, rename, move and star files; organize them into folders.
- Keep files private or create revocable sharing links with optional expiry.
- Download files with streaming and HTTP range support.
- Restore files from Trash within the configured recovery window.
- Manage your profile, password, sessions, storage activity and API keys.
- Connect your application using the synchronous Python SDK.
- Operate your deployment through an owner console with recorded usage, transfer activity, incidents and backup controls.

See the [durability test results](docs/planning/revamp/DURABILITY-CASES.md) and [remaining hosted-release work](docs/planning/revamp/TODO.md#december-16-release-gates).

## File size limits

A standard deployment accepts files up to 2,000 mebibytes (2,097,152,000 bytes, about 2.10 gigabytes). The application's absolute client ceiling is 2 gibibytes (2,147,483,648 bytes, about 2.15 gigabytes). The default is lower because standard Telegram accounts have a provider part-count limit. Operators can configure a smaller limit.

The staging stack transferred and downloaded two concurrent 2 gibibyte files with a simulated Telegram provider. Live Telegram delivery at the default maximum still requires hosted verification.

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

Install the released SDK from PyPI:

```bash
python -m pip install telestore==0.2.2
```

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

Files are private by default. See the [SDK README](sdk/python/README.md) for resumable and background uploads, sharing, streaming downloads and recovery. The server checkout includes the SDK and its tests for contract verification. The [SDK 0.2.2 release](https://github.com/mxyptlik/telestore-python/releases/tag/v0.2.2) provides a wheel, source archive and SHA-256 checksums.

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
