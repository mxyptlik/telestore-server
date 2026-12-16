# API connection and control contracts

Status: additive API proposal. Existing contracts are inventoried in [product understanding](01-PRODUCT-UNDERSTANDING.md); none of the proposed routes below currently exists unless marked existing. Keep current SDK paths/response compatibility and publish an OpenAPI schema before frontend implementation consumes new endpoints.

## Shared behavior

Same-origin browser requests send credentials and X-CSRFToken on mutation. SDK callers continue `x-api-key`; never use browser API keys as a substitute for session authorization. New owner APIs use `/api/v1/`; restricted operations APIs use `/api/v1/ops/`. Version is in path; additive fields are compatible, semantic changes require migration/versioning.

All timestamps ISO-8601 UTC; bytes are integers; durations seconds; IDs opaque strings in new contracts. Responses carry `X-Request-ID`; request body validation is explicit, unknown mutation fields rejected. Error envelope:

```json
{"error":{"code":"source_unavailable","message":"Retained upload bytes could not be verified.","field_errors":{},"retryable":false,"request_id":"req_demo","operation_id":"<uuid>"}}
```

Existing routes keep existing error shapes; frontend adapter normalizes both. 401 means absent/expired authentication, 403 permission/disabled feature with code, 404 unavailable resource under disclosure policy, 409 stale state/conflict, 410 expired receipt/deleted result, 413 size, 429 bounded admission/rate with Retry-After, 503 dependency unavailable. Avoid redirecting API calls to an HTML login page. Do not put provider raw error/token/URL in user messages.

Lists accept opaque `cursor`, `limit` 1–100 (default 50), allowlisted sort and filters; stable sort key includes unique ID. Cursor binds filters/sort/scope and snapshot cutoff where supported. `has_more`, `next_cursor`, `observed_at` and optional count accuracy explain pagination. Filter changes reset cursor. Search is owner-scoped, bounded-length, filename/ID metadata search; no promise of content indexing.

No owner cache shared publicly; `Cache-Control: private, no-store` for keys, shares, capability/action responses; safe conditional revalidation may be added for scoped read inventories. Frontend invalidates affected list/detail/summary queries after confirmed mutations. Scope query keys by principal/environment; clear on sign-out.

## Identity, capabilities and provisioning

**Proposed GET `/api/v1/session/`** returns authenticated user identity plus permissions and capabilities. It does not return session bearer values, raw keys or bot metadata. A public unauthenticated projection may reveal only login/signup/Google availability; operator policy remains private.

```json
{"user":{"id":"u_demo","full_name":"Demo operator"},"permissions":["files.read"],"capabilities":{"uploads":{"enabled":true,"max_file_bytes":2147483648,"browser_concurrency":2,"resumable":true},"sharing":{"enabled":true,"max_expiry_seconds":31622400},"recovery":{"owner_window_days":60,"retain_after_expiry":true},"operations":{"visible":false}},"config_generation":"cfg_demo","observed_at":"2026-10-20T12:00:00Z"}
```

Illustrative response, not a new owner quota or production config. Enabled controls reflect server policy and prerequisites; server still enforces every action. Define which options require restart and derive effective limits from enforcing code, not all declared settings. Operator permissions are Django permission checks, not trusted client arrays.

**Proposed GET `/api/v1/provisioning/`** returns state `ready|pending|blocked`, safe reason and next action. If signup becomes asynchronous, introduce a durable provisioning operation and idempotent worker before exposing pending state. Current signup remains atomic until then; do not pretend this read route makes provisioning asynchronous.

## Owner resources and workflow

| Proposed route | Methods | Contract/dependency |
|---|---|---|
| `/api/v1/files/` | GET | Paged owner list; q, mime_group, access, recovery, sort, cursor; total_count optional/approximate |
| `/api/v1/files/<file_id>/` | GET | Safe metadata, access, provenance and allowed actions; excludes raw Telegram locations |
| `/api/v1/files/<file_id>/events/` | GET | Sanitized owner lifecycle events; paginated, not raw staff diagnostics |
| `/api/v1/transfers/` | GET | Durable owner job discovery; phases/source/date filters; local unaccepted files remain client-side |
| `/api/v1/transfers/<operation_id>/` | GET | Job/phase/version/reason/poll guidance, source/attempt summaries and actions |
| `/api/v1/transfers/<operation_id>/events/` | GET | Ordered append-only domain timeline with event cursor/version |
| `/api/v1/recovery/summary/` | GET | Verified-copy coverage, policy, eligible denominator and exceptions, last verification |
| `/api/v1/usage/` | GET | Upload/storage summaries and measured request/delivery datasets separately labelled |
| `/api/v1/integration/check/` | GET | Harmless key-authenticated identity/capability check; bounded rate; no secret echo |

Existing upload/receipt/share/delete/restore/replica/backup routes remain the mutation path initially. New frontend adapter consumes them and honors their server response. New versioned mutations can wrap domain services later; do not fork their authorization logic.

Example proposed transfer projection:

```json
{"operation_id":"<job-operation-uuid>","upload_id":42,"task_id":"<legacy-task-id>","filename":"report.pdf","size_bytes":438120,"status":"processing","phase":"reconciling","state_version":7,"reason_code":"provider_outcome_unknown","phase_started_at":"2026-10-20T11:59:00Z","observed_at":"2026-10-20T12:00:00Z","progress":{"received_bytes":438120,"provider_bytes":null,"provider_total_bytes":null},"source":{"retained":true,"verified_at":"2026-10-20T11:58:00Z"},"allowed_actions":["refresh"],"next_poll_after_seconds":10,"file_id":null}
```

`provider_bytes=null` means not measured, not zero. `source.retained` requires backend-aware verification and freshness, not local path existence for S3. `retry_allowed` also checks feature policy, eligible phase, no uncertain attempt, retained verified bytes and authorization. Monotonic `state_version` rejects older refresh/event overwrites. Do not reconstruct job status from Celery result state.

Receipt hardening keeps existing POST/HEAD/PATCH/complete paths, adds consistent dashboard-upload feature admission and capacity checks, validates chunk count/offset/size and bounded resource use. HEAD can advertise chunk_max_bytes/expiry alongside confirmed offset. Handle repeated complete idempotently and return the associated stable job. Fix client retry loops and S3-aware retry before promising reliable resume across all deployments. New admission-off policy must explicitly define existing receipt completion so rollout does not strand accepted data.

Public sharing currently authorizes public true/false and expiry. Any new one-link-per-version capability needs model/token change; do not imply old revoked indefinite URLs can never become public again if the same file is later reshared. Delete/restore increment versions and preserve their existing guarantees. There is no access-log audit in owner UI until instrumented and authorized.

## Operations read APIs

| Proposed route | Data and bounded query |
|---|---|
| `/api/v1/ops/overview/` | Incident impact, health summary, backlog, freshness, release; no raw cloud credentials |
| `/api/v1/ops/services/` | Dependency nodes/edges with status/source/observed_at/age/threshold |
| `/api/v1/ops/transfers/`, `/<operation_id>/` | Scoped cross-owner diagnostics under explicit permission; owner identities minimized |
| `/api/v1/ops/workers/`, `/resources/` | Incarnations, queue subscriptions, effective slots/leases/drain, heartbeat |
| `/api/v1/ops/transports/` | Bot/channel/session/gateway aliases, mode, cooldown/verification and effective limits |
| `/api/v1/ops/alerts/`, `/<id>/` | Group/severity/state/delivery/evidence/runbook/acknowledgment |
| `/api/v1/ops/backup-runs/`, `/<id>/` | Scope, progress, partial outcomes and safe copy verification |
| `/api/v1/ops/recovery/` | Coverage/age/exceptions, archive/drill summaries without key/path disclosure |
| `/api/v1/ops/deployments/`, `/config/` | Release/config generation per process; redacted effective settings and restart flags |
| `/api/v1/ops/audit/` | Actor/action/target/reason/authorization/result; fixed retention/pagination |
| `/api/v1/ops/telemetry/series/` | Allowlisted metric and aggregations/time range, at most 6 series/1000 points per series |
| `/api/v1/ops/telemetry/logs/` | Structured service/severity/reason filters; bounded window/page, no arbitrary backend language |

Freshness envelope is shared:

```json
{"data":[],"source":"worker-heartbeat","observed_at":"2026-10-20T12:00:00Z","generated_at":"2026-10-20T12:00:02Z","fresh_for_seconds":60,"availability":"available","partial":false,"next_cursor":null}
```

Availability enum `available|not_configured|not_collected|unavailable`; staleness computed from observation age and declared TTL, with server clock delta tolerance. Health enum `healthy|degraded|unhealthy|unknown|disabled`. A successful read request does not make the underlying service healthy. Zero-node or missing-heartbeat results remain explainable.

Start with polling. SSE may be added only with authenticated owner/operator scoping, bounded replay cursor, heartbeat/backpressure, deployment proxy support and reconnect/version tests. Do not add WebSockets merely for an animated console.

## Operations command API

Proposed POST `/api/v1/ops/actions/preview/`:

```json
{"action":"worker.drain","target":{"type":"worker","id":"<uuid>"},"expected_version":4,"parameters":{},"reason":"Deploy compatible worker release"}
```

Response includes `plan_token`, action version, explicit effect (stop new claims, finish active transfers), current lease count, blocked prerequisites, expiry (recommended 60s) and `requires_confirmation=true`. Preview is read-only except its audit entry; bind token to actor and body digest, keep it opaque to browser.

Proposed POST `/api/v1/ops/actions/execute/` with `Idempotency-Key` sends plan_token/reason. A replay with same key/body returns same action/result; same key/different body returns 409. Persist intent before dispatch and audit denied/blocked/executed/outcome events. GET `/api/v1/ops/actions/<id>/` returns `accepted|executing|succeeded|failed|outcome_unknown`, current version, summary and item outcomes. Preview success never guarantees execution; recheck role, scope, target generation and safety invariants immediately before effect.

Database backups, deployment restarts and large scopes are async operations with explicit executor identity. Never pass arbitrary shell arguments/query strings to an executor. A mutation timeout offers “Check action status”, not “Try again” with a new key. Source retention, fencing and unknown-provider rules outrank operator convenience.

## Compatibility, tests and rollout

Publish fixtures for existing 200 final, 202 accepted, expired receipt 410, offset conflict 409, feature_disabled 403, unknown outcome, review required, source missing, revoked/private share, partial backup and stale command. Generate TS schemas from the agreed API spec; validate success/error payloads at boundaries.

Test owner/key isolation, CSRF, disabled feature parity, operator permissions, object-level cross-owner access, cursor tampering, parameter bounds, action preview expiry/state conflict/replay and secret redaction. Contract tests use database/fake providers; browser journeys then exercise real same-origin HTTP in isolated settings. Keep SDK regression suite unchanged until an explicitly versioned extension is introduced. Roll out read routes first, shadow-compare summaries, then owner adapters, then audited controls behind server flags. Rollback preserves old routes and action history.

## Revised file-manager metadata requirements

Folders, rename/move and favourites are proposed new capabilities. Extend the owner metadata API with `parent_id`, `display_name` and `starred`; add owned Folder records with unique sibling-name policy and cycle prevention. Create/list/move operations must check every source and destination against the authenticated owner. Moving and renaming modify metadata without re-uploading provider bytes. Keep original upload filename for audit/download policy where needed. Folder deletion should initially require empty folders; recursive deletion needs an explicit selected-items preview and per-item outcomes. Thumbnail URLs must inherit file access/expiry controls, never become permanent public leakage paths. Shared collection means owner-created outgoing links only. See F05–F07 for acceptance.

## Owner analytics extension

Add the superadmin-only overview/timeseries/users/upload-summary contracts defined in [10](10-OWNER-ADMIN-ANALYTICS.md). Initial platform access requires authenticated active is_superuser; ordinary/staff-only accounts cannot query platform totals. Missing instrumentation returns null plus collection status, never fabricated zero.
