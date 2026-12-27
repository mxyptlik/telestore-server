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
| INV-UPL-003 | The split path is modelled: `specs/upload/Parts.tla#ReadyImpliesComplete` (INV-PRT-001). This rule is about upload *jobs*, the single-message path in `core/tasks.py` / `core/upload_execution.py`, which no model covers yet: a small `specs/upload/Jobs.tla` (claim, send, unknown outcome, link the file) | Stage 3 |
| INV-ACC-001 | Not a good fit for TLA+. The property test planned instead exists: `tests/evaluation/test_access_properties.py` calls every endpoint in the URL configuration as every kind of outsider. Owner to confirm "design n/a". | Owner decision |
| INV-CMP-001 | A wire contract is checked by transcript replay (L6), not a model. Owner to confirm "design n/a" so the ledger can say so explicitly. | Stage E follow-up |
| INV-CHK-009 | A lock-protected counter in one process (`files/upload_slots.py`), tested with real threads. Owner to confirm "design n/a". | Stage E follow-up |
| INV-CHK-005 | Covered by L6 transcripts; the legacy sequential protocol is the same wire contract as INV-CMP-001. Owner to confirm "design n/a". | Stage E follow-up |
| INV-DLD-001 | Byte order is a sequential property, tested with real streams. A model is worth writing when several pieces are fetched at once (FASTER-FILES.md, step 3) | Faster files 3 |

## Production monitors (L9) still to write

| Rule | Planned monitor | Stage |
|---|---|---|
| INV-ACC-001 | Request-level audit: count 403/404 answers on another owner's file ids per user per day and alert on spikes (needs request logging the product does not keep yet) | Control Center (7a) |
| INV-SHR-001 | Count served downloads whose share token is expired/revoked at serve time (should be 0; needs a counter in the share view) | Control Center (7a) |
| INV-CMP-001 | Track SDK `User-Agent` versions and their 4xx/5xx rates; alert when a released SDK version's error rate rises | Control Center (7a) |
| INV-CHK-005 | Same SDK-version error-rate monitor, filtered to resumable endpoints | Control Center (7a) |
| INV-TGA-001 | Telegram reports a session used twice (`AuthKeyDuplicatedError`); today it raises the alert `download_login.login_needed`. Count it separately | Control Center (7a) |
| INV-DLD-001, INV-DLD-003 | Count downloads that end early or with an error, by cause | Control Center (7a) |
| INV-DLD-004 | Record how long uploads and downloads wait for a login; alert when a download waited behind an upload or the reverse. Today a fallback raises an alert | Control Center (7a) |

## Other open items

- `INV-UPL-003`: after a send, nothing re-reads the Telegram message to prove it still exists. A sampled
  `stored_messages_exist` monitor needs a rate-limited Telegram read. Stage 2 did not add it: its monitors
  check part rows, not Telegram. Still open, for parts and single-message files alike.
- `INV-UPL-004`: crashpoints cover the resumable receipt path and Stage 2's per-part pipeline. The Celery
  transfer path for single-message files (`core/tasks.py`, `core/upload_execution.py`) still has none.
- mutmut cannot run on native Windows (it needs `fork`), so Python mutation scores come from the nightly
  CI job. A local Windows run needs WSL with a Python that has `pip`/`venv`. The nightly mutmut jobs,
  including the Stage 2 modules, crashed at the start until 2026-12-26. First scores are in RESULTS.md. Tests
  were added on 2026-12-27 for `files/parts/views.py` and `files/parts/pipeline.py` (both below 70%), and
  `adaptive.py` got its own job; the next nightly run gives the first scores for all three.
  `tools/ast_mutation_sample.py` gives a local sample that is not comparable with mutmut's score.
- `Parts.tla` limits (`specs/upload/README.md`): one crash, one failure, two workers, W up to 2; 3 parts are
  not combined with dedup or a corrupt chunk; liveness assumes a live worker keeps its lease.
- Deletion (`specs/deletion/README.md`): a worker that dies while holding a file's operation lock blocks the
  owner's restore until an operator unlocks it, while the recovery deadline keeps running. Decide whether that
  needs an alert or an extended deadline.
- Deduplication: two one-message files that share a message can never both be purged, because each purge refuses
  while the other file's row exists. Decide the behaviour before messages are shared.
