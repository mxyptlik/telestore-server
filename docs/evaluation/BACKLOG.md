# Evaluation backlog: planned checks

The ledger may mark a design property or a production monitor as
`planned:docs/evaluation/BACKLOG.md`. That is only allowed when the rule ID is
listed here with the work still to do and the stage expected to do it. The
ledger checker verifies the ID appears in this file. When the check lands,
replace the `planned:` entry in the ledger and delete the line here.

This list is part of the "be honest about limits" principle: these rules are
true today according to example tests and code review, but the named layer
does not check them yet.

## Design models (L2) still to write

| Rule | Planned model | Stage |
|---|---|---|
| INV-UPL-003 | `specs/upload/Parts.tla` covers "ready only if every piece is stored" once files have parts | Stage 2 |
| INV-DEL-001 | `specs/deletion/Lifecycle.tla`: soft delete, restore, purge, replicas, provider deletes that time out | Stage 3 (before dedup shares messages) |
| INV-DEL-002 | same lifecycle model, property `RestorableUntilDeadline` | Stage 3 |
| INV-ACC-001 | Not a good fit for TLA+. Planned instead: an L4 property test that generates users, keys and files and calls every endpoint in `core/access.py` as a non-owner. Owner to confirm "design n/a". | Stage 3 |
| INV-SHR-001 | small `specs/sharing/Links.tla` (share, revoke, expire, re-share version bumps) or owner-confirmed "n/a" with a property test | Stage 4 (better sharing) |
| INV-CMP-001 | A wire contract is checked by transcript replay (L6), not a model. Owner to confirm "design n/a" so the ledger can say so explicitly. | Stage E follow-up |
| INV-CHK-005 | Covered by L6 transcripts; the legacy sequential protocol is the same wire contract as INV-CMP-001. Owner to confirm "design n/a". | Stage E follow-up |

## Production monitors (L9) still to write

| Rule | Planned monitor | Stage |
|---|---|---|
| INV-ACC-001 | Request-level audit: count 403/404 answers on another owner's file ids per user per day and alert on spikes (needs request logging the product does not keep yet) | Control Center (7a) |
| INV-SHR-001 | Count served downloads whose share token is expired/revoked at serve time (should be 0; needs a counter in the share view) | Control Center (7a) |
| INV-CMP-001 | Track SDK `User-Agent` versions and their 4xx/5xx rates; alert when a released SDK version's error rate rises | Control Center (7a) |
| INV-CHK-005 | Same SDK-version error-rate monitor, filtered to resumable endpoints | Control Center (7a) |

## Other open items

- `INV-UPL-003`: after a send, nothing re-reads the Telegram message to prove it still exists. A sampled
  `stored_messages_exist` monitor needs a rate-limited Telegram read and is deferred to Stage 2 parts.
- `INV-UPL-004`: crashpoints cover the resumable receipt path only. The Celery transfer path
  (`core/tasks.py`, `core/upload_execution.py`) gets crashpoints with Stage 2's per-part pipeline.
- F-3 (`docs/evaluation/RESULTS.md`): a crash between writing a staged copy and committing its job leaves an
  orphaned file in the staging root. The `staging_orphans` monitor reports it, but nothing removes it. A
  cleanup (delete orphans older than the grace period, after the monitor's check) is a storage-hygiene item,
  not a correctness one; decide it with Stage 2's staging changes.
- mutmut cannot run on native Windows (it needs `fork`), so Python mutation scores come from the nightly
  CI job. A local Windows run needs WSL with a Python that has `pip`/`venv`.
- S-1 (`docs/evaluation/RESULTS.md`, `INV-SHR-001`): un-sharing does not bump `share_version`, so re-sharing
  with the same absolute `expires_at` revives links issued before the revocation. Pinned by a strict `xfail`
  in `tests/evaluation/test_seed_rules.py`. Fix (bump the version on un-share) needs the owner's go-ahead;
  remove the `xfail` with it.
