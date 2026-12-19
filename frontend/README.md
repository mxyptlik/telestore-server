# TeleStore web app

The React/TypeScript frontend for TeleStore: the public website, the developer documentation at `/docs/` (Python SDK guide, SDK reference, self-hosting and contributing), the customer file manager and the deployment-owner console. This is the repository's only web frontend.

[Project overview](../README.md) · [Contributing](../CONTRIBUTING.md) · [UI implementation guide](../docs/development/FRONTEND.md)

## Run the built app

From the repository root, after installing Python dependencies:

```bash
cd frontend
npm ci
npm run build
cd ..
python tools/run_build_preview.py
```

Open http://127.0.0.1:8010/landing/. The preview uses generated data and blocks provider traffic; see the [fixture accounts](../README.md#try-the-web-app). For real storage, configure Django, Redis and workers using the [self-hosting guide](../docs/guides/SELF_HOSTING.md).

Django serves `dist/index.html` and the built `/static/` assets. Build output is generated locally and is not committed.

## Frontend development

Start a configured local Django instance on port 8000, then from this directory:

```bash
npm ci
npm run dev -- --host 127.0.0.1
```

Vite defaults to port 5173. API proxy paths are defined in [vite.config.js](vite.config.js). The built same-origin application is the reference setup for complete flow testing. Set matching CSRF/CORS origins for development as described in the deployment guide.

Copy [.env.example](.env.example) to `.env.local` for public frontend configuration:

- `VITE_REPOSITORY_URL`: repository linked by the developer pages; defaults to `https://github.com/mxyptlik/telestore-server`.
- `VITE_GOOGLE_CLIENT_ID`: optional public OAuth client ID; must match the backend configuration.

Vite variables are bundled into browser assets. Server credentials belong in the backend environment.

## Code map

| Path | Purpose |
|---|---|
| `src/App.tsx` | Application routes and session guards |
| `src/pages/` | Website, account, storage and owner screens |
| `src/components/` | Shared layout, file inspector, upload tray and brand |
| `src/api/`, `src/lib/` | API access, shared types and helpers |
| `src/store/` | UI preferences and transfer state |
| `tests/` | Component, page, routing and store regression tests |
| `public/brand/`, `public/art/`, `public/fonts/` | Icons, artwork and local fonts |

Tests import source with `@/`, mapped to `src/` by both Vite and TypeScript. Application requests use the existing Django authentication and ownership checks; client-side route guards do not grant server access.

## Checks

```bash
npm test
npm run type-check
npm run lint
npm run build
```

UI changes should preserve keyboard access, responsive layouts, light/dark themes and reduced-motion behavior. Use real loading, empty and error states; add backend support before introducing a new working control.

## License

Application code is [MIT licensed](../LICENSE). Bundled fonts have their own [SIL Open Font Licences](public/fonts/README.md).

## Google sign-in setup

Login and signup include a Google option. Until a client ID is supplied, it is visible but disabled with a Coming soon label, and no Google script or authentication request is made.

When ready, set the same OAuth web client ID in backend GOOGLE_CLIENT_ID (or the GOOGLE_CLIENT_IDS allowlist) and frontend/.env.local as VITE_GOOGLE_CLIENT_ID. Keep FEATURE_GOOGLE_LOGIN=True. Rebuild with npm run build and restart Django. The existing Google Identity Services flow then replaces the pending option; no separate client secret is used by this ID-token sign-in flow.
