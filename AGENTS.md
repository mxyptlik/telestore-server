# TeleStore agent entry point

This directory is the application repository root. `frontend/` is the sole web frontend; do not create a parallel prototype, template frontend or replacement app. Django serves its built `frontend/dist/index.html`. Keep normal web routes and SDK/REST compatibility.

Read [PRODUCT.md](PRODUCT.md), [frontend guide and parity record](docs/development/FRONTEND.md), [current status](docs/planning/revamp/BUILD-STATUS.md) and [TODO](docs/planning/revamp/TODO.md). For deployment read [SELF_HOSTING.md](docs/guides/SELF_HOSTING.md); for architecture read [SYSTEM_DESIGN.md](docs/architecture/SYSTEM_DESIGN.md). Older design plans describe intent; current source, migrations and tests settle implementation details.

Preserve the approved simple file-storage UI. Owner console access requires authenticated `is_superuser`, checked by the server. Ordinary users see only their files and personal usage. Never use sample metrics in production or reinterpret file counts as HTTP traffic.

When functionality needs missing backend support, implement the contract, permission checks, persistence/instrumentation and tests first, then connect the UI. Follow [the missing-backend protocol](docs/planning/revamp/AGENT-START-HERE.md). Full probes, tracing, alert delivery, rollups and additional owner commands remain unfinished; do not mark them complete from a UI mock.

Checks from this root: `python -m pytest -q`; `python manage.py makemigrations --check --dry-run --settings=TeleStore.settings_test`. From `frontend/`: `npm test -- --reporter=dot`, `npm run type-check`, `npm run lint`, `npm run build`.

`tools/run_build_preview.py` runs this same build on loopback with isolated generated QA data and provider access blocked. Keep real databases, Telegram sessions, secrets, upload staging and provider content intact. Update status/TODO after a completed slice. No deployment or live-provider mutation is implied by local UI work.

Server action gates live in `core/access.py`; preserve ownership, credential, CSRF, feature and state checks. Permissions belong only in the authenticated current-user response. Do not render role/permission lists or endpoint catalogues in the product UI. Internal automation credentials are not user roles. SDK simplification and MCP are proposals only; obtain explicit implementation scope before changing the SDK.

Repository organization: read [layout and test conventions](docs/development/REPOSITORY_LAYOUT.md). Backend tests belong in tests/<app>/, frontend tests in frontend/tests/, SDK source/tests in sdk/python/. Runtime directories remain at their existing configured paths.
