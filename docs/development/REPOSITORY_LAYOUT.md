# Repository layout

The application root remains the inner TeleStore repository (next to manage.py). Git roots, app labels, migration modules, Celery task names and public SDK imports are unchanged.

| Directory | Purpose |
|---|---|
| TeleStore/ | Django settings, URL configuration, Celery, ASGI/WSGI |
| authentication/, core/, files/, operations/ | Django application code and migrations |
| tests/ | Backend tests grouped by application |
| frontend/src/ | UI application source |
| frontend/tests/ | UI tests grouped by source area |
| frontend/public/ | Fonts, icons and static artwork |
| sdk/python/telestore/ | Public Python SDK package (version/API unchanged) |
| sdk/python/tests/ | SDK regression tests |
| sdk/python/examples/ | Explicit manual SDK examples; not automatic tests |
| tools/ | Development utilities and isolated preview launcher |
| docs/architecture/ | Architecture and design decisions |
| docs/guides/ | Operational and deployment guides |
| docs/development/ | Contributor and agent references |
| docs/planning/ | Plans, proposals and revamp backlog/evidence |
| docs/archive/ | Historical documentation |
| artifacts/reports/ | Existing generated PDF reports |

## Testing and imports

From the repository root:

```bash
python -m pytest -q
python manage.py check --settings=TeleStore.settings_test
python manage.py makemigrations --check --dry-run --settings=TeleStore.settings_test
cd frontend
npm test -- --reporter=dot
npm run type-check
npm run lint
npm run build
```

Backend tests use absolute application imports (for example `from core.models import User`). Root conftest.py keeps Django/test database setup and the external network guard. Pytest discovers tests/ and sdk/python/tests/ with importlib mode to avoid collisions between both tests packages. It loads SDK source from sdk/python rather than a stale installed package.

Frontend tests import source and mock modules using @/; Vite resolves the alias to frontend/src and TypeScript checks both src and tests.

SDK development installation: `python -m pip install -e ./sdk/python`. Imports remain `from telestore import TeleStoreClient`. Standalone SDK tests run from sdk/python with `python -m pytest -q`.

## Explicit maintenance commands

Loose scripts now use Django management command discovery. Importing them performs no operations.

```bash
python manage.py show_channels
python manage.py update_channel --room-id ROOM_ID --chat-id=-100CHANNEL_ID
python manage.py configure_primary_bot --bot-id BOT_ID
```

The last command reads BOT_TOKEN from the process environment and deactivates other bots. It requires an explicit existing bot ID; normal pool synchronization remains `python manage.py sync_bot_from_env`. None of these mutating commands were run against real data during this reorganization.

## Runtime and deployment

Database, sessions, staging, scratch and scheduler state remain in their existing configured locations. They were not moved during a running system. Any future runtime directory consolidation requires stopping services and explicitly migrating configured paths. The preview still uses only .build-preview/; its launcher path and frontend/dist output are unchanged.

No gateway, database service or deployment stack is introduced by this directory reorganization. Dockerfile stays at the root; deployment instructions are in docs/guides/SELF_HOSTING.md.
