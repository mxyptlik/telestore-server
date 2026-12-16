# Owner admin: product analytics and monitoring

Updated2026-10-21. Primary user: **project owner / Django superadmin**. This is platform-wide administration, separate from each customer's file storage and usage. Proposed backend work, not existing live analytics.

## Access and navigation

- Initial gate: authenticated, active `core.User` with `is_superuser=True`, enforced on every admin endpoint and command. `is_staff=True` alone is insufficient.
- Superadmin gets platform totals, diagnostics and authorised controls. Optional delegated operator permissions from04 are a later extension, not an onboarding requirement for the owner.
- Consumer navigation must not contain the admin link for ordinary users. Direct URL/API requests still return403. Hiding links is not authorization.
- Initial sections: Overview, Users, Files & uploads, Services, Incidents, Backups, Deployments, Audit.

## Overview metrics

| Metric | Exact meaning | Current evidence / backend work |
|---|---|---|
| Total accounts | Persisted customer accounts; display staff/test exclusions explicitly | `core.User` inherits `date_joined`, `is_active`, staff/superuser fields. Add superadmin aggregate API. Keep “all accounts” and “customer accounts” distinct. |
| New signups | Accounts created during the selected interval, grouped by `date_joined` | Query existing field. Count once per account, including OAuth. Provisioning completed is a separate metric. |
| Active users: DAU/WAU/MAU | Distinct authenticated customer accounts performing a qualifying action in rolling24h/7d/30d | Add activity instrumentation. `last_login` alone is not activity. Browser file browsing, accepted upload, authenticated download, share change and successful SDK operations qualify; background polling, health checks, bots and admin activity do not. |
| Online now | Distinct customer browser sessions with a heartbeat within5min | Optional new heartbeat/session sensor. Label separately from DAU. SDK traffic does not imply an online browser. |
| Uploads accepted | Unique logical uploads accepted for processing during interval | Use `UploadJob`/receipt relationships; cover legacy synchronous paths explicitly. Do not count chunks or each retry as a new upload. |
| Files processed | Unique logical uploads reaching **confirmed storage success for the first time** during interval | Persist a deduplicated completion event/time at successful commit. A retained `StoredFile` count is inventory, not historical throughput. |
| Processed bytes | Original file bytes of those successful logical uploads | Sum size once per completed upload. Replicas/retries are separate transport workload. |
| Pending / processing / failed | Current logical-job states plus failure rate over a stated cohort/window | `UploadJob` status/phase provides snapshots. Preserve terminal history; mutable updated_at is not an exact completion timestamp. |
| Stored files / bytes | Current active customer file inventory; Trash/retained copies reported separately | Explicit `StoredFile.objects` vs `all_objects`, deleted_at/purged_at filters. Replica bytes are a separate physical footprint. |
| Downloads / egress | Completed file streams and bytes actually sent | Instrument streaming completion, ranges and aborts. HTTP200 or a file lookup is not a completed download. Track browser/SDK/anonymous share traffic separately. |
| API requests / errors / latency | Real request counts, status families, p50/p95/p99 over a stated window | Request/stream middleware and telemetry from04. Never derive these from file counts or synthetic logs. |

SDK activity maps to the owning TeleStore account. The SDK customer's own app users are not automatically identifiable; do not invent an end-user count. Anonymous share viewers are separate anonymous traffic, not authenticated active accounts.

## Collection and aggregation

1. Add a minimal durable `PlatformEvent` (proposed): UUID, event type, occurred_at, received_at, account_id, logical operation_id, source (`web/sdk/system`), outcome, bytes and idempotency key. Never store raw API keys, signed URLs, file contents or arbitrary request bodies.
2. Emit account creation once after transaction commit, across password/OAuth flows. Emit activity only after authenticated qualifying actions. Emit upload completion once from the authoritative success transition, including legacy successful paths. Reuse the existing durable outbox where suitable; do not report success before a DB commit.
3. Enforce unique event/dedup keys. Retries, reconciliation, duplicate task delivery, backup replication and restore must not multiply successful-upload totals. Preserve failed-attempt metrics separately.
4. Maintain hourly/daily rollups plus deduplicated account/day activity. For exact rolling24h/7d/30d, retain bounded hourly account activity or query events within the real cutoff. Daily buckets alone are insufficient near boundaries.
5. Store UTC; APIs return interval and timezone. UI offers Today/7d/30d/custom. Specify whether a chart uses calendar days or rolling windows. Mark partial current buckets. Include event coverage start and late-event handling.
6. Query existing users/files for historical counts where reliable. Do not backfill historical activity, stream completion or success timing from guesses. Return `null` + `not_instrumented`/coverage metadata for unavailable history; UI displays “Not collected yet”, not zero.
7. Initial freshness: operational widgets15–60s, product rollups≤5min. Add observed_at, data_through, collection status and stale-after. Cache platform summaries server-side; do not scan raw events on every page refresh.

## Proposed APIs

All are new, superadmin-only, additive `/api/v1/ops/` endpoints:

| Endpoint | Payload / filters |
|---|---|
| `GET analytics/overview` | totals, signups, active accounts, processed files/bytes, backlog, downloads, request errors; from/to/timezone/source |
| `GET analytics/timeseries` | allowlisted metric, bounded interval/granularity, buckets with coverage and partial status |
| `GET users` | paginated accounts; signup/provisioning state, last qualifying activity, storage and upload totals; allowlisted filters |
| `GET uploads/summary` | logical uploads vs attempts, outcomes, bytes, queue age, duration and source split |

Response envelope example: `{"observed_at":"<UTC>","data_through":"<UTC>","coverage_start":"<UTC>","metrics":{"active_users_24h":{"value":null,"status":"not_instrumented"}}}`. Metrics carry units, definition version and interval. Exact schema/OpenAPI and permissions tests must precede UI wiring. Source timestamps must not be replaced by browser refresh time.

## Acceptance checks

- Create accounts through both signup paths: correct totals, no double counting, separate failed provisioning.
- One user performs20 actions: DAU increases by1. SDK activity counts its account once. Polling/health checks add0. Test rolling cutoff and timezone boundaries.
- One upload has3 attempts and duplicate task delivery: processed files1, processed bytes counted once, attempts3. Backup/restore do not create another upload success.
- Delete a file: inventory decreases; historical successful uploads remain. Interrupted download is not completed egress.
- Ordinary user and staff-only user receive403 for platform analytics and commands; superadmin can view. Public/private file credentials never leak in events.
- Instrumentation disabled/backlog delayed: no-data/stale status appears, not a fabricated zero or current timestamp.
- Kill a worker/API/provider independently and verify service alerts through the routes in04. Restore and rollback drills remain release gates.

Delivery: F10 adds sensors, events, rollups and APIs; F11 adds owner dashboard/users/charts plus operational views; F12 adds audited controls. Keep the initial overview concise: accounts, signups, active users, processed files/bytes, current workload and service health. Detailed traces stay one click deeper.
