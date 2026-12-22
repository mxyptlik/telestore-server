# TeleStore roadmap: 0 → 1

Goal: as close to OneDrive as possible for users, and a storage API developers love.
Every stage follows the [Evaluation Philosophy](../evaluation/PHILOSOPHY.md).

| Stage | What | Status | Plan |
|---|---|---|---|
| 0 | Clean house: commit work, sync to `telestore-server` via PR, live instance, baseline timings | Commits and sync PR done; live instance + timings pending | Codex instructions in chat |
| **E** | **Evaluation foundation:** invariant ledger, TLA+ in CI, Hypothesis/fast-check, fake Telegram, crashpoints, SDK replay, ledger check. Retrofit onto Stages 1 and 2 | Built locally; first GitHub nightly run pending | [01](../evaluation/PHILOSOPHY.md) §9 |
| 1 | Fast uploads: no hash pre-pass, adaptive parallel chunks, resume after refresh, dedup, folder upload, progress panel | Built locally; dedup check off by default | — |
| 7a | Control Center, health basics (`/metrics`, probes, queue depth, disk), **pulled forward** so Stage 2 rollout can be watched | Not started | [03](CONTROL-CENTER.md) A2 |
| 2 | Big files: split into parts, pipeline, seeking, per-part lifecycle | Built locally, `split_uploads` off by default; live Telegram drills and rollout pending | [02](STAGE-2-BIG-FILES.md) |
| 3 | Trust: encryption, off-Telegram backup (S3/R2/B2), data export, ToS/privacy, abuse reports, rate limits | Planned | — |
| 4 | OneDrive feel: previews (PDF, video, audio, text, 3D), thumbnails, WebDAV mount, PWA, version history, better sharing | Planned | — |
| 5 | Developers: OpenAPI, JS/TS SDK, direct-upload links, webhooks, one-command self-host, async Python SDK | Planned | — |
| 6 | Compression (zstd, selective, client-side) | Optional, last | — |
| 7 | **Control Center:** runtime settings, infrastructure health, founder analytics, custom dashboards, two-way Telegram ops bot, MCP agent tools, support inbox | Planned (A2 pulled forward as 7a) | [03](CONTROL-CENTER.md) |

## Recommended order

`0 → E → 1 (finish + retrofit) → 7a → 2 → 3 → 7 (rest) → 4 → 5 → 6`

## Where things live

The evaluation philosophy lives in `docs/evaluation/`; stage plans live in `docs/planning/`.
