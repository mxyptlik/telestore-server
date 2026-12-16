> Owner scope update2026-10-21: the initial console is for the project owner/superadmin. Enforce active authenticated `is_superuser` on all platform APIs; staff alone is insufficient. Delegated roles below are optional later extensions. Product analytics and metric definitions are in [10](10-OWNER-ADMIN-ANALYTICS.md).

> Revised scope: this is the **admin/engineering** specification. Consumer storage uses familiar files, folders, upload, share, download and trash; backend terminology stays out of that UI. Implementation ordering is F10–F12 in the revised backlog.

# Application observability, monitoring and control centre

Status: proposed architecture, not installed telemetry or live operations. Grounding: existing jobs/attempts/outbox/leases/bot health/alerts/recovery models. See [evidence register](02-EVIDENCE-AND-GAPS.md). Proposed targets below require production calibration; they are not current service guarantees.

## Architecture and signal flow

```mermaid
flowchart LR
  RUM[Opt-in browser errors and web vitals] --> Ingest[Bounded same-origin telemetry ingest]
  Web[Django API and stream completion] --> Collector[OpenTelemetry Collector]
  Tasks[Celery publication and execution] --> Collector
  Transport[Bot and Telethon adapters] --> Collector
  Sensors[Worker Beat DB Redis disk gateway sensors] --> Collector
  Ingest --> Collector
  Collector --> Store[Metrics logs and traces backend]
  Models[Durable domain events and outcomes] --> Projection[Scoped operational read models]
  Store --> Query[Server-side bounded query adapter]
  Projection --> API[Operations API]
  Query --> API
  API --> UI[Restricted control centre]
  UI --> Command[Authorized command service and audit]
  Command --> Executors[Domain and deployment executors]
  External[Independent external synthetic probes] --> Alerting[Alert routing and incident records]
  Store --> Alerting
  Alerting --> Channels[Primary paging plus Telegram-independent fallback]
```

Choose one telemetry backend in implementation. Recommended portable profile: OTLP Collector + Prometheus-compatible metrics + centralized logs/traces, using managed hosting or supported self-hosted stack according to actual operations capacity. Optional AWS profile: ADOT/OTLP, CloudWatch Logs/custom metrics, X-Ray/Application Signals where supported, Synthetics and alarm notification. No AWS resources/account access are created by this plan; do not introduce CloudWatch Omni without an explicit product/region decision. Keep query/export adapters behind Django; the browser never receives cloud credentials or unrestricted query tokens.

The console owns domain-specific summaries and actions, while deep diagnostics may link to an existing telemetry backend under its own authorization. Do not rebuild a general-purpose log analytics engine. Define one cross-system correlation policy and one authoritative source per panel.

## Services and required evidence

| Service/resource | Collect | Health meaning and freshness proposal |
|---|---|---|
| Browser | JS errors, failed navigation/API, LCP/INP/CLS, app release | Aggregated field windows, sampled; absence is not a health proof |
| Django web | Rate/errors/duration, DB time, active requests, stream TTFB/completion/abort | Local liveness; readiness checks bounded dependencies; metrics ≤60s old |
| Database | Availability, connection saturation, query latency, locks, size, backup freshness | Read-only bounded probe; distinguish reachable from healthy capacity |
| Redis broker/result | Availability, queue length/oldest age, publish failures, memory/evictions | Broker and optional result backend separate; durable job state remains authoritative |
| Beat | Scheduler heartbeat, expected task last/next run, scheduling lag | Independent periodic heartbeat; >2 missed intervals is stale |
| General workers | Process incarnation/queue subscriptions, idle heartbeat, active tasks, capacity | Heartbeat every 20s even idle; >60s warning, >90s unknown/offline after calibration |
| Session worker/owner | Process ownership, alias, authorization state, concurrency, lock wait, flood waits | A lock owner is not a dead worker; ownership conflicts have distinct diagnosis |
| Staging/receipts/scratch | Backend availability, retained/pending-cleanup bytes, partial receipt age, free disk | Source versus scratch distinguished; cleanup failures must not delete retry sources |
| Bot pool/channel | Verified membership age, cooldown, available slots, categorized failure | Unknown/expired verification distinct from denied; sanitized aliases only |
| Local Bot API gateway | Mode/config fingerprint, bounded health probe, upload/download outcomes, disk pressure | Separate service; optional/not configured is valid; no token-bearing URL exposure |
| Telegram provider | Success/failure/flood wait and response timing by transport | Observed dependency behavior, not a claim of global Telegram uptime |
| Backups | Runs/outcomes, verified coverage, oldest unprotected file, DB archive age and drill date | Last successful run alone does not prove every file protected |
| Alert delivery | Attempts/lag/channel success, cooldown, provider failure | Alerts persist when delivery fails; fallback route must not depend on Telegram |
| Deployment/collector | App release/config generation, startup failures, collector dropped spans/queue | Missing telemetry itself triggers a no-data alert |

## Correlation and schemas

Generate validated request IDs at ingress; accept trace context under a bounded trust policy. Correlate `request_id`, `trace_id`, application `operation_id`, `job_id`, `attempt_id`, `attempt_number`, `state_version`, worker incarnation and release. Job operation ID is stable; each attempt's correlation marker is distinct. Never confuse a Celery task ID with final application identity.

Persist allowlisted trace context with outbox publication metadata or a separate telemetry linkage record, not a provider receipt. Inject into Celery headers; extract in workers. A delayed attempt starts a new span linked to acceptance rather than holding a browser request span open for minutes. Link retries to original operation. Instrument actual stream iteration/finally to record completion and partial failure after HTTP headers were sent.

Proposed structured log envelope:

```json
{"timestamp":"2026-10-20T12:00:00Z","level":"WARN","service":"telestore-worker","release":"<git-sha>","environment":"staging","event":"upload.outcome_unknown","request_id":"req_demo","trace_id":"<trace-id>","operation_id":"<job-operation-uuid>","attempt_id":"<attempt-uuid>","state_version":7,"transport":"bot","reason_code":"provider_outcome_unknown","duration_ms":1200}
```

Illustrative schema, not a real incident. Redact tokens, passwords, cookies, authorization headers, signed share URLs/query strings, session files/paths, invite links, phone/email and raw content. Telegram HTTP paths contain tokens: instrumentation must replace them with method templates before logs/spans/export. No raw filename/user ID/file ID as metric labels; high-cardinality identifiers belong in restricted structured logs/traces and use internal pseudonymous IDs where possible. Browser telemetry excludes key reveal/code clipboard contents and never records session replay by default.

Metrics use low-cardinality attributes: service, release, environment, route template, method, status class, transport, bounded outcome/reason category and worker pool. Cap custom reason labels and map unknowns to `other`. Proposed instruments:

| Instrument | Type/unit | Definition |
|---|---|---|
| `telestore.http.requests` | Counter / requests | Server requests by route/status, including failures |
| `telestore.http.duration` | Histogram / seconds | Header response latency for nonstreaming routes; separate stream timing |
| `telestore.download.first_byte` | Histogram / seconds | Authorized request until first delivered content byte |
| `telestore.download.outcomes` | Counter | Complete/upstream_error/client_abort/timeout; actual bytes emitted separately |
| `telestore.download.bytes` | Counter / bytes | Bytes emitted by app stream; not inferred from file count or Content-Length |
| `telestore.upload.accepted` | Counter | One logical accepted job, deduplicated by durable transition |
| `telestore.upload.outcomes` | Counter | Confirmed success/failure/review by operation; attempts counted separately |
| `telestore.upload.queue_wait` | Histogram / seconds | Acceptance until valid execution claim |
| `telestore.upload.phase_age` | Gauge / seconds | Aggregated oldest age by phase, no per-job metric series |
| `telestore.outbox.pending`, `.oldest_age` | Gauge / entries, seconds | Durable unpublished intent backlog and age |
| `telestore.resources.active`, `.quarantined` | Gauge / slots | Claimed and quarantined capacity by resource kind/pool |
| `telestore.staging.bytes`, `.cleanup_pending` | Gauge / bytes | Authoritative staged/cleanup state plus storage reconciliation |
| `telestore.backup.coverage` | Gauge / fraction | Eligible active files meeting verified-copy target / eligible active files; denominator included |
| `telestore.backup.oldest_unprotected` | Gauge / seconds | Age of oldest eligible file below target |
| `telestore.alert.delivery` | Counter | Outcomes by channel/category; no raw message detail |

Retries and duplicate task deliveries must not double-count logical operations. A periodic reconciliation/exporter can derive durable totals when event export loses a message; define watermark/deduplication in the instrumentation ticket. Missing series never fills historical charts with zeros unless the collector confirms an empty observed interval.

## Control-centre screens and diagnosis

Overview prioritizes active incidents and customer impact, then request health, transfer backlog and recovery exposure. A dependency map is a navigation aid: selecting web/broker/worker/gateway opens measured signals, latest evidence, affected operations and runbooks. Each indicator shows observation time, collection age and source.

Transfers offers phase/reason/age/transport/worker filters, redacted event timeline, attempt history, outbox publication, source availability and next safe action. Resources shows pool capacity, claims, heartbeat and quarantine; channels/bots use aliases. Recovery shows eligible/verified/uncertain/suppressed coverage, run partial failures, encrypted archive inventory and last drill. Alerts distinguishes trigger, delivery, acknowledgment and resolution. Deployments shows release/config generation per process and migration compatibility. Audit shows requested/authorized/executing/outcome events with actor/reason/target; log explorer is bounded by time/query allowlist and access.

Default 15-minute operational window; selectable 1h/6h/24h/7d within retention. Timestamp display uses browser timezone with explicit timezone label, ISO UTC in exports. Frozen incident window persists across tabs and deep links. Refresh defaults 15s for summaries, 5–10s active job details, 30–60s inventory; pause/last-updated control. Query caching never mixes owner and operator scope. Empty/no permission/backend unavailable/partial results/stale are first-class states.

## Permissions and action contract

Proposed permissions: `ops.view_summary`, `ops.view_jobs`, `ops.view_sensitive_diagnostics`, `ops.ack_alert`, `ops.retry_job`, `ops.drain_worker`, `ops.manage_admission`, `ops.run_backup`, `ops.reconcile`, `ops.manage_policy`, `ops.manage_deployment`. Viewer reads sanitized diagnostics; operator receives specific actions; admin handles policy/deployment and privilege grants. Grant via Django Groups/permissions initially; existing `is_staff` does not automatically grant every new permission. API keys remain owner credentials, not operator credentials. Cross-owner support access must be permissioned/audited.

All new commands use POST with session+CSRF; apply authorization on preview and execution. A preview returns action/target/current version, prerequisites, impact, disabled reason, expires_at and an opaque plan token bound to actor, parameters and version. Execution sends plan token, idempotency key and reason. Recheck policy/version/prerequisites transactionally; return 409 on change and require refreshed impact. Async commands return 202 action ID and a pollable result. Unknown effect stays unknown; repeated HTTP response loss is resolved through the same action ID/idempotency key.

| Control | Current foundation | Required behavior before UI enables it |
|---|---|---|
| Retry eligible failed job | Existing owner retry | Backend-aware source verification; scoped permission and no retry for unknown provider outcome |
| Acknowledge/resolve alert | Alert fields | Acknowledgment model/actor/reason, delivery suppression and resolution evidence |
| Drain worker | Registration state | Workers check drain at claim; existing transfers finish; no forced duplicate session ownership |
| Pause admission | Startup feature policy | Durable generation-aware admission policy across all receipt/API paths; accepted work/status remain accessible |
| Backup run | Protected trigger/current runner | Scoped preview, no duplicate concurrent run, per-file results and provider uncertainty handling |
| Reconcile outcome | Existing service/commands | Verify exact provider identity; never mark success from filename/elapsed time; audit evidence |
| Change retention/flags | Startup config | Read effective config first; proposed config changes show restart requirement; historical impact dry run |
| Restart/scale process | External deployment system | Narrow deployment adapter and authenticated executor; never shell text from browser; respect one-owner topology |
| Quarantine release/unlock | Existing inspect/unlock concepts | Stopped-worker evidence, exact fencing token/generation, controlled staff action; not a one-click reset |
| Purge | Existing guarded domain service | Explicit item scope/retention eligibility, reviewed impact, per-copy outcomes; no bulk purge default |

Read-only mode ships before action controls. Unsupported actions show an explanation in implementation docs; do not ship inactive buttons that imply backend support. No arbitrary SQL, shell, bot-token editor or direct database row patch in the console.

## SLO/SLI and alert proposals

Initial 30-day targets, subject to agreed traffic/hosting budgets:

| SLI | Candidate target | Exclusions/interpretation |
|---|---|---|
| Metadata/API availability | 99.5% successful eligible requests | Define eligible methods/routes; expected invalid-auth/validation 4xx excluded; 5xx and timeouts included |
| Metadata latency | p95 ≤500ms, p99 ≤1.5s | Excludes file-byte transfer/provider wait, measured separately |
| Accepted upload terminal outcome | ≥99% confirmed success or explicit actionable terminal state within size-class window | Not a storage success SLA; report confirmed-success rate separately; review is not success |
| Small upload queue delay | p95 ≤30s under agreed load | Transfer duration depends on size/provider; show cohorts ≤20MiB, 20–200MiB, >200MiB |
| Download completion | ≥99% eligible started streams complete | Client aborts separated; do not count headers-only success as complete |
| Recovery coverage | ≥99% eligible active files meet configured replica target within 24h | Disabled/unconfigured policy labelled; backup metadata not substituted for verification |
| Monitoring freshness | ≥99% required collector windows available | No-data is an incident condition, not an empty healthy chart |

Burn rate = observed bad-event fraction / error-budget fraction. Propose fast+slow window page only when both 5m/1h exceed 14.4x or 30m/6h exceed 6x, with minimum sample counts and independent probe confirmation for low traffic. Tune after 14 days of baseline data. Suggested direct alerts: outbox oldest >120s for 5m; no session worker heartbeat >90s with queued session work; critical staging free-space reserve breached; growing review_required cohort; backup uncovered age >24h; collector no data >5m. These thresholds are proposals, not observed deployment limits.

Durable incident groups use service/environment/reason family and affected time window; do not open one page per failed chunk. Acknowledge with owner; cooldown duplicates; escalation uses independent paging/email/webhook if Telegram unavailable. Do not silently close a symptom alert before the underlying recovery risk is resolved.

## Runbooks and drills

| Symptom | Inspect first | Safe response | Confirmation |
|---|---|---|---|
| Queued jobs growing | Outbox age, broker, Beat heartbeat, worker queue subscriptions | Restore broker/Beat/eligible worker; preserve staged sources; avoid resubmitting owner files | Same job progresses once; no duplicate attempt send |
| Provider outcome unknown | Attempt send intent/marker/receipt, worker incarnation and lease | Reconcile exact identity; quarantine disputed ownership; escalate review if unresolved | Provider receipt matches job destination and metadata before final commit |
| Session busy | Lock owner and active transfer, web download/recovery callers, duplicate processes | Drain conflicting process; stop only the identified owner through deployment workflow | Single owner, no overlapping session files, waiting operations resume |
| Bot/channel failures | Membership verification age, permissions, cooldown, gateway mode | Restore permission/config through protected operator workflow; bounded probe | New controlled test upload and authenticated download both work |
| Partial download spike | TTFB, completion bytes, upstream/client abort classifications | Inspect provider/network/WSGI capacity and timeout settings; do not call all 200s successful | Fixture streams complete and range resume preserves content |
| Staging pressure | Receipt partials, accepted source inventory, scratch, cleanup backlog | Reduce new admission; clean only safe completed/expired preacceptance state | No accepted uncertain job source lost; free reserve restored |
| Backup partial failure | Per-file source/copy evidence, destinations, suppressed/legacy mappings | Retry confirmed-safe work; reconcile uncertain sends before copying again | Identity verified, coverage denominator accurate, source protected |
| Database loss drill | Archive engine/version/key/access and independent Telegram metadata | Decrypt into NEW isolated target, verify integrity, reconstruct read-only app first | Sample private retrieve/restore succeeds; RPO/RTO measured, never inferred |
| Monitoring blind spot | Collector queue/dropped spans/export auth and independent probes | Restore telemetry; label charts stale; keep durable domain history | Fresh correlated evidence from browser/request/worker/provider appears |

RPO/RTO are open business decisions. Proposed drill objective for modest deployment: metadata recovery point ≤24h and restore ≤4h; these are uncommitted planning defaults requiring full rehearsal. A copy in another channel under the same Telegram account is not an independent provider/credential failure domain. Store encrypted database backups and recovery keys with independent access/retention; never expose decryption keys to the console.

## Data retention, costs and verification

Starting proposal: metrics 30d high resolution/90d aggregates; debug logs 7d, operational logs 30d; traces 7d; audited control events 180d pending owner/legal policy. Sample normal traces 5%, preserve error/slow exemplars within exporter budgets; no “100% errors” claim if head sampling has already dropped them. If tail sampling is used, size collector buffers and document loss under overload. Application domain audit retention is distinct from telemetry retention and content-retention policy.

Cap ingestion per service and field size, batch exports, memory-limit collector, drop debug/noisy spans first, monitor exporter queue and ingestion volume. Start with request/resource/transfer outcomes, then add detail justified by incidents. Actual cost needs region, traffic and retention; no fabricated monthly price.

Acceptance drills inject broker loss, worker death after send, missing staged source, wrong receipt offset, stale/reversed event, provider flood wait, gateway outage, full scratch, backup partial failure and collector outage using fake services first. Then execute scoped non-production Telegram/S3/PostgreSQL drills. Every dashboard metric must have known fixture input and expected aggregation; every command must prove unauthorized/stale/replayed execution cannot bypass domain invariants.

Primary design references: [OpenTelemetry propagation](https://opentelemetry.io/docs/languages/python/propagation/), [Python instrumentation](https://opentelemetry.io/docs/languages/python/instrumentation/), and [Strands observability organization](https://strandsagents.com/docs/user-guide/sdk/observability-evaluation/observability/). The signal and control design here is TeleStore-specific; it does not imply Strands agent instrumentation covers Django/Celery automatically.
