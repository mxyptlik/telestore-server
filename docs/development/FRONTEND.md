# Frontend source of truth

The application repository root is `TeleStore/`, containing `manage.py`, this documentation, the Django apps, SDK and the **only frontend: `frontend/`**. The enclosing workspace is not a second application. Existing Git repositories and runtime data were not moved.

## Entry points

| Purpose | Source / route |
|---|---|
| Client bootstrap and routes | `frontend/src/main.tsx`, `frontend/src/App.tsx` |
| Shared theme/layout | `frontend/src/app.css`, `storage.css`, `components.css` |
| Shared controls | `components.css` retains only styles used by current components; it is not another theme |
| Brand and artwork | `frontend/public/brand/`, `frontend/public/art/`; fonts/licenses in `frontend/public/fonts/` |
| Website | `/landing/`; `/` shows landing when signed out, files when signed in |
| Customer app | `/files/uploaded/` |
| Personal usage | `/dashboard/usage/`; `/dashboard/analytics/` redirects here |
| Developer hub / SDK docs | `/developers/`, `/docs/`, `/docs/client-library/` |
| Owner console | `/owner/`; server-confirmed superuser required |

There is no fallback template UI. A missing build reports a build-required response. Build once from `frontend/` with `npm ci && npm run build`, then start Django. For development, `npm run dev` proxies the APIs to Django on port 8000. For disposable offline QA, run `python tools/run_build_preview.py` from the repository root and open port 8010; this uses the same React build and blocks provider access.

## Former frontend parity, checked before removal

| Former feature | Current implementation | Verification |
|---|---|---|
| Landing and sign-in/sign-up navigation | LandingPage, LoginPage, SignupPage | Route/access tests; browser auth QA |
| Email/password registration, login, logout | JSON auth APIs, React forms; successful legacy form POSTs still redirect | `tests/authentication/test_client_contracts.py`, `test_customer_journeys.py` |
| Optional Google sign-in | Existing Google identity configuration and React form integration retained | Existing authentication tests; configured provider required for live verification |
| Upload, progress and asynchronous completion | Global UploadTray/transferStore; resumable receipts and recovery | transfer/API/recovery tests; local receipt QA; actual provider staging remains pending |
| File listing, open/view/download | UploadedFilesPage, FileInspector, existing authenticated/range download APIs | Library, download-name and backend streaming tests |
| Recent files and stored-byte totals | Recent view, sidebar totals, new UsagePage | Personal usage endpoint tests and UI tests |
| Personal daily/7-day/30-day file activity | `/dashboard/usage/json/`, current-inventory counts and UTC daily chart | `tests/core/test_usage.py`, UsagePage tests |
| File type distribution | Top five MIME types plus Other, covering every current file | Usage tests, including empty accounts and type overflow |
| Source API key on recent activity | Usage recent-file table shows recorded API key name | Owner-scoped payload; absent key displays an em dash |
| Search, sort, file details | Real library API/query URLs and inspector | Customer journey/library tests; browser search QA |
| Sharing, expiry, revoke and link copy | FileInspector and existing share APIs | Customer journey, library and sharing tests |
| Delete to Trash, restore and recovery | RecycleBinPage, recovery API | Recovery, receipt and customer journey tests |
| Generate/reveal/copy/revoke API keys | ApiKeysPage, once-only raw-key reveal | ApiKeysPage and backend auth/key tests |
| Profile, password, active sessions, preferences | SettingsPage and real settings APIs | Settings and customer journey tests |
| SDK guidance | Public DocsPage plus standalone SDK package | Docs tests and SDK regression suite |
| Platform statistics/monitoring/control | Separate owner-only OperationsPage and operations APIs | Operations tests and access-boundary tests; remaining work in BUILD-STATUS |

Folders, nested organisation, rename/move, favourites, file-type filters, grid/list and bulk Trash are also in the current build. No old private/customer capability was dropped for cleanup.

The former 2 GiB quota was hardcoded, not an enforced product limit. File-derived fake HTTP statuses, request counts and bandwidth labels were not carried forward as measurements. Current personal usage is explicitly inventory; platform request metrics use the owner collectors. Current-inventory activity excludes deleted files and is not an immutable lifetime upload ledger.

## Removed superseded material

- Django HTML frontend templates and their standalone `static/main.js` / `static/styles.css`.
- Unused React home-dashboard/analytics screens, API adapter and associated unused types.
- Old global CSS and override filenames; active component styles consolidated into `components.css` and the approved theme into `app.css`.
- Static concept preview, incumbent harness, rejected motion composition, duplicate concept assets and loose old screenshots.
- Obsolete packet/hash verification tools and rejected-design visual reports. Source architecture evidence and current application QA evidence remain documentation, not alternate applications.

Legacy JSON endpoints remain available for compatibility, although the new client does not use their old synthetic analytics fields. No database, provider content, staging, Telegram session, SDK or Git repository was removed.

## Continuation

Read [BUILD-STATUS](../planning/revamp/BUILD-STATUS.md), [TODO](../planning/revamp/TODO.md) and [owner analytics](../planning/revamp/10-OWNER-ADMIN-ANALYTICS.md). Actual provider completion/download/restore and real deployment still need authorized staging verification. Missing backend work must follow the [implementation protocol](../planning/revamp/AGENT-START-HERE.md); a polished screen alone does not implement monitoring.
