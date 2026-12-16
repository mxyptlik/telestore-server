# Review Remediation Plan

> Historical plan. Use `SYSTEM_DESIGN.md` and `PROJECT_GUIDE.md` for current state.

Baseline: review dated 2026-09-09; HEAD 1cd5a9e with existing uncommitted
sharing, bot-pool, SDK, and recovery work. Preserve that work, explicitly stage
source only, and never commit runtime databases, credentials, or uploads.

## Delivery sequence and acceptance

1. Repository and test safety (S01, F01, T01-T03, B03): narrow ignores,
   untrack runtime artifacts without deleting local files, track frontend helpers,
   force isolated test configuration, enable full discovery and network blocking.
   Acceptance: source-only commits; unit tests cannot use live configuration.
2. Access security (S02-S09): safe preview responses, session identifiers,
   verified account linking, disabled-user rejection, CSRF, sanitized errors,
   validation and supported dependencies. Acceptance: adversarial regression tests.
3. Upload correctness (U01-U04, U07, U09): database-only status, effective Redis
   deadlines, atomic attempts and retry rules, retained recoverable staging,
   cleanup/reconciliation. Preserve upload_large_file_task's public name/signature.
   Acceptance: duplicate execution/retry cannot change an active or successful job.
4. Transfer and pool correctness (U05-U06, U08, U10-U11, B04): retrievable size
   routing, bounded transfers, reliable deletion, shared bot coordination and
   explicit session ownership. Acceptance: mocked boundaries plus opt-in live
   transfer/restore tests; no live credentials used by default.
5. Dashboard and SDK (F02-F07, K01-K03): copy/visibility fixes, expiry-safe
   sharing, persisted job identity, retry/resume, honest analytics/settings,
   streaming and preflight validation. Acceptance: UI and SDK behavior tests.
6. Backup and provisioning (B01-B02): consolidate metadata-safe backup,
   distinguish unavailable diagnostics from confirmed loss, safe registration,
   provisioning invariants. Keep destructive automatic failover disabled until
   a real restore drill is approved and passed.
7. Release gates and cleanup (T04): clean-checkout build, complete tests,
   deployment startup/volumes, environment guide, dependency checks, remove
   genuinely orphaned paths and update API documentation.

## Commit policy

Commit focused source/test/documentation groups with descriptive messages.
Existing source changes included in a commit must be identified as checkpointed
work, not newly authored fixes. Do not push or rewrite history automatically.

## Before and after

Before: 85 passed/2 failed with default discovery; 109 passed/14 failed with
full discovery. Frontend checks passed but no behavioral tests existed. Six
frontend helper files were ignored. Detailed baseline is the sibling
TeleStore-review-2026-09-09.md report. Record actual after-results and remaining
items in REPAIR_RESULTS.md, without labelling partial work complete.

## Operational work requiring the owner

Rotate exposed bot/API credentials and revoke Telegram sessions. Coordinate any
Git history rewrite separately. Confirm deployment domain/TLS, shared staging,
worker topology and recovery policy. These cannot be proven by local code tests.
No live .env values will be printed, replaced, or committed.
