# Stage 7: TeleStore Control Center (admin control panel)

Status: plan v0.1, 2026-12-19. Follows the [Evaluation Philosophy](../evaluation/PHILOSOPHY.md). Mostly risk tier **B**; settings that affect data or access are tier **A**.

## The ask

One place where the company runs TeleStore:

1. **Control.** Today the deployment's settings live in environment variables; the safe ones become changeable here, with guardrails.
2. **Observe.** See the health of servers, workers, queues and Telegram: the job Grafana and Prometheus would do.
3. **Understand.** See signups, uploads, active users and growth: what founders track.
4. **Customizable** to TeleStore's needs, and **explicit**: every bit of data we have, clearly defined.
5. **Agent-compatible.** You can talk to an agent that can read everything, propose actions, and message you on Telegram for approval.

## What already exists (we extend it, not rebuild)

The **owner console** at `/owner/` is for active superusers only.

| Piece | Where | What it does today |
|---|---|---|
| Overview metrics | `operations/views.py` `overview` | Accounts, customers, signups, stored files/bytes, trash, processed uploads, requests, 5xx errors, mean response time, active users 1/7/30d, download streams, job states |
| Time series | `timeseries` | Signups, processed files and bytes per day |
| Users, uploads, downloads | `users`, `uploads`, `downloads` | Summaries |
| Service health | `services` | App, DB (`SELECT 1`), upload workers and queue heartbeats, latest backup. **Broker and Telegram are marked `not_collected`.** |
| Incidents | `incidents` | Open `OperationalAlert`s (already delivered to Telegram by `core/alerts.py`) |
| Audit | `audit` | Recovery events + owner command receipts |
| Controls | `commands.py`, `backup_views.py` | Retry a confirmed-failed upload (preview → confirm → receipt), trigger a backup run |
| Feature flags | `core/features.py` | 22 flags. **Read from settings/env only, changeable only by redeploying.** |
| Frontend | `frontend/src/pages/OperationsPage.tsx`, `OwnerBackupPanel.tsx`, `OwnerRetryPanel.tsx` | One page |

**Strengths to keep:**
- "Unknown is not zero": the `not_collected` / `partial` statuses
- typed, owner-only, read-only APIs
- guarded commands with receipts and audit

**Gaps** (also listed in `operations/README.md`):
- no runtime settings
- no broker or Telegram probes
- no latency percentiles
- no queue depth
- no staging disk usage
- no daily active-user rollups
- no Prometheus export
- no customizable dashboards or alert rules
- no agent interface
- alerts are one-way

## Pillars and slices

### A1. Control: runtime settings registry (tier A)

- A typed **settings registry**: each setting has a name, type, bounds, default, description, risk tier, and whether it is runtime-editable.
- Feature flags + safe operational knobs become editable:
  - upload limits
  - Telegram transfer concurrency
  - rate limits
  - Stage 1 `max_parallel_chunks`
  - Stage 2 part window
  - alert thresholds
- **Never editable in the UI:** secrets, database URLs, the Telegram API hash, session strings, signing keys. These stay in env.
- Env stays the bootstrap. An env value can **lock** a setting, so the console shows it read-only with the reason "locked by environment".
- Every change goes through **preview → confirm → apply**:
  - a reason is required
  - an audit record is written first
  - one-click revert
  - change history per setting
  - optional "apply until" (auto-revert)
- Cached with short TTLs, so workers pick up changes within seconds. A setting change is an event, visible on charts as an annotation.

### A2. Observe: infrastructure health (Grafana/Prometheus role)

- **`/metrics` endpoint** in Prometheus format, protected by a token or network allowlist. Exports:
  - request latency **histograms** (p50/p95/p99 per route)
  - error rates
  - Celery queue depth per queue (from Redis)
  - task runtimes and failures
  - worker heartbeats
  - staging disk used/free
  - upload throughput (from Stage 1 measurements)
  - Telegram transfer rate, FloodWait count and seconds, per session
- **Active probes:**
  - broker ping
  - Telegram probe per session/bot (a lightweight authorized call, rate-limited)
  - DB latency
  - disk space
- Prometheus and Grafana stay **optional**: teams that run them can scrape `/metrics`. The console also draws the key charts natively, so a self-hoster gets health views without extra infrastructure.
- A **health score** per service with the evidence behind it, keeping the existing honest wording ("heartbeat proves X, not Y").

### A3. Understand: product and business analytics

- **Daily rollups** (a scheduled task writes one row per day), so history is cheap and permanent:
  - signups
  - DAU/WAU/MAU
  - uploads (count, bytes, by source: web, SDK, share)
  - downloads and views
  - shares created and opened
  - API keys created and used
  - storage growth
  - trash restores
- **Funnel:** signed up → first upload → second-day return → first share → API key created.
- **Cohorts:** weekly signup cohorts and their 1/7/30-day retention.
- **Upload quality:** success rate, median and p95 upload speed, time to first byte, resume rate, failure reasons.
- **Top lists:** largest accounts by storage, the most active SDK clients.
- **Storage forecast:** a linear projection of growth from the last 30/90 days.
- **Privacy rule:** analytics use counts and IDs, never file contents. File names are shown only on drill-down, to the owner, and are logged in the audit.

### A4. Explicit and customizable

- **Metric catalog page:** every metric and setting, with its definition, source, unit, collection start date, status (`available` / `partial` / `not_collected`) and the code that produces it. Generated from one registry, so adding a metric is one entry and appears everywhere.
- **Custom dashboards:** pick widgets, arrange them, save named views ("Launch day", "Telegram health").
- **Alert rules** editable in the console: metric, threshold, duration, severity, channel. They feed the existing `OperationalAlert` pipeline.
- **Data export:** CSV/JSON for any chart or table.

### A5. Two-way Telegram ops bot

- Alerts already go to Telegram. Make the bot two-way:
  - `/status`, `/incidents`, `/today` (key numbers), `/upload <id>` (look up a job)
  - inline buttons: **Acknowledge**, **Snooze 1h**, **Open in console**
  - **Approve / Reject** on a pending owner command (a retry, a setting change, a backup), only for linked owner Telegram accounts, with the receipt and audit recorded
- A separate bot token from the storage bots, so ops traffic never competes with file transfers.

### A6. Agent-compatible (MCP)

- An **MCP server** for TeleStore operations, using scoped **owner API tokens** (separate from user API keys; can be revoked, expire, and are audited).
- **Read tools:**
  - `get_overview`
  - `query_metric(name, range)`
  - `list_incidents`
  - `get_service_health`
  - `get_upload_job`
  - `list_settings`
  - `get_metric_catalog`
- **Write tools** reuse the receipt pattern. An agent can only **propose** a change (`preview_setting_change`, `preview_retry_upload`), which creates a receipt. **Execution needs the owner's approval** in the console or via the Telegram bot's Approve button. An agent can never approve its own proposal.
- Daily or weekly **briefing**: the agent summarizes what changed, what broke and what grew, and posts it to Telegram.
- **Support inbox (later):** users message a support bot; tickets appear in the console; the agent drafts replies and the owner approves before sending.

### Security (applies to every slice)

- Owner access requires a superuser **plus MFA** (add TOTP for owner accounts if not present) and short sessions.
- Every write is audited **before** it takes effect, using the existing receipt model.
- Rate limits on owner APIs; `/metrics` and the MCP server are off by default and token-protected.
- No secrets ever returned by any API, chart, bot or agent tool.

## Ledger rows to add

| ID | Rule |
|---|---|
| INV-OPS-001 | Every owner or agent write produces an audit record before it takes effect. |
| INV-OPS-002 | An agent-proposed action never executes without a separate owner approval. |
| INV-OPS-003 | A runtime setting is always within its declared bounds; an invalid value is rejected, never applied. |
| INV-OPS-004 | A setting locked by environment cannot be changed at runtime. |
| INV-OPS-005 | Secrets are never returned by any console API, `/metrics`, bot reply or agent tool. |
| INV-OBS-001 | An uncollected metric is reported as `not_collected`, never as zero or healthy. |
| INV-OBS-002 | Daily rollups, re-run for the same day, produce identical rows (idempotent). |

TLA+ is worth it for **A1 + A5/A6 approvals**: concurrent proposals, approvals, reverts and expiries. Property tests cover the settings bounds and rollup idempotency.

## Suggested order

1. **A2 health basics** (`/metrics`, probes, queue depth, disk), **before Stage 2 rolls out**, so you can watch big-file uploads.
2. **A1 settings registry**, so Stage 1/2 knobs can be tuned without redeploying.
3. **A3 analytics rollups**, so the founder numbers start accumulating history early (data you don't collect today is lost forever).
4. **A4** catalog, dashboards, alert rules.
5. **A5** two-way Telegram bot.
6. **A6** MCP agent tools, then the support inbox.
