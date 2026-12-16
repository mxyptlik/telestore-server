# Deployment monitoring and owner operations

This Django application records platform activity and provides the deployment-owner console. Access requires an authenticated, active superuser; staff status alone is insufficient. Customers see personal storage activity in the main application.

[Project overview](../README.md) · [System design](../docs/architecture/SYSTEM_DESIGN.md) · [Incident criteria](../docs/guides/INCIDENTS.md)

## Recorded information

- Customer registrations and current rolling active-account counts.
- Stored-file totals and deduplicated upload-completion events.
- HTTP request aggregates and application stream completion/abort/failure counts.
- Worker registrations and scheduled queue-consumption heartbeats.
- Existing operational alerts, recovery events and command receipts.
- Persisted file-backup runs and owner-initiated backup dispatch.

Metrics distinguish an observed zero from missing collection. Coverage starts when the collector begins recording; the service does not reconstruct historical activity from unrelated timestamps. Stream byte counts measure what the application yielded, not what the client received.

## Runtime

The app, middleware, routes and schedules are already registered in the project. Apply migrations before starting a new release, then run Django, both Celery queues and one Beat scheduler using the [self-hosting guide](../docs/guides/SELF_HOSTING.md).

Request and stream aggregates have a 90-day retention schedule. Queue heartbeats are scheduled every 30 seconds and become stale after 120 seconds. A heartbeat proves a worker consumed a task through that queue; it does not prove that every worker or Telegram is healthy.

## Controls

Owner controls use server-side authorization and CSRF checks.

- **Backups:** list recorded runs and deliberately queue a new file-replica run. Duplicate active owner submissions are blocked. An uncertain dispatch remains pending for inspection.
- **Upload retry:** preview and execute a narrowly eligible confirmed-failure retry, with a short-lived receipt, version checks, idempotency and audit. Accepted means queued; workers still determine success.

Backup channels must be configured for each room. File replicas do not replace database snapshots. Read the [backup/recovery guide](../docs/guides/BACKUP_RECOVERY.md) before enabling scheduled runs.

## Code map

| Module | Purpose |
|---|---|
| `models.py`, `migrations/` | Metrics, coverage, heartbeat and command persistence |
| `events.py`, `signals.py` | Activity and upload-completion recording |
| `middleware.py`, `streaming.py` | Request and delivery instrumentation |
| `commands.py` | Guarded upload-retry domain operations |
| `views.py`, `backup_views.py` | Owner-only application interfaces |
| `tasks.py`, `management/commands/` | Queue heartbeat and retention tasks |

## Tests

From the repository root:

```bash
python -m pytest tests/operations -q
```

Tests use isolated settings and a test database with external provider connections blocked. Live worker, broker and Telegram drills are separate deployment checks.

## Current limits

Independent uptime/broker/provider probes, distributed tracing, latency percentiles, historical daily active-user rollups, comprehensive collector-gap detection and deployment-management controls remain unfinished. Incidents currently come from recorded upload failures; see the [exact criteria](../docs/guides/INCIDENTS.md). Do not label uncollected signals as healthy.

## License

[MIT](../LICENSE).
