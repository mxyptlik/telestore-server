# TeleStore

TeleStore is personal cloud file storage with a Python SDK developers can embed in their products. The web app uses familiar file-storage tasks: upload, browse, search, organise, preview, download, share and restore.

- Customers manage their own files, folders, API keys, account and storage usage.
- Developers integrate the same storage service through REST or the synchronous Python SDK.
- Public-link recipients access explicitly shared files, subject to expiry and revocation.
- The project owner/superadmin uses a separate platform console. Staff status alone does not grant access.

The React app in `frontend/` is the only frontend. `/` is the public landing page for signed-out visitors and redirects signed-in users to their files. `/landing/` always shows the website. `/developers/` covers source, self-hosting and contributions; `/docs/` covers SDK and deployment tasks.

Django controls authentication, ownership, metadata, sharing and transfer state. Telegram channels hold file content; the database holds file references and access policy. Celery, Redis and durable staging support asynchronous transfers and recovery. The optional Local Bot API gateway is separate deployed software. See [system design](docs/architecture/SYSTEM_DESIGN.md), [SDK/deployment guide](docs/guides/SELF_HOSTING.md) and [implementation status](docs/planning/revamp/BUILD-STATUS.md).

Upload acceptance, provider confirmation and completed storage are distinct states. The UI must reflect the recorded state. Personal usage measures current owned files, not HTTP requests or bandwidth. Owner telemetry must come from actual collection; full observability is still incomplete.

The approved design is a quiet sage/forest file manager, with original retro desktop windows and motion on the landing page. Keep consumer copy short. Infrastructure details belong in owner views and documentation.
