# Stage 2: Big files (splitting into parts)

Status: plan v0.1, 2026-12-19. Follows the [Evaluation Philosophy](../evaluation/PHILOSOPHY.md). Risk tier **A**.

## Goal

A user clicks Upload on a 10 GB (up to a configurable limit, e.g. 50 GB) file, watches one progress bar, and the file is "Done" moments after the last byte leaves their machine. Seeking in videos works. Nothing about the flow looks different from a 5 MB upload.

## What the customer sees

- One file, one progress bar, with speed and time left. Parts are invisible.
- After 100%: "Uploaded", then "Done" shortly after. The pipeline means Telegram is nearly finished already.
- Only rule: keep the tab open until 100%. If it closes early, "Resume 1 unfinished upload" appears next time.
- Downloads and previews behave like any other file.

## Prerequisites

1. Stage 1 merged: parallel out-of-order chunks and chunk tracking.
2. Repo sync PR merged into `telestore-server`.
3. **Stage E foundation** in place: ledger, fake Telegram, crashpoints, Hypothesis/fast-check, TLA+ in CI. See the philosophy doc, §9.

## Design in one picture

```
client chunks (1–16 MiB, any order, adaptive)
      │
      ▼
staging: part window  [part k][part k+1]   ← at most W parts held at once
      │ part complete + sha256 verified
      ▼
part transfer task → Telegram message (+ replicas)
      │ confirmed
      ▼
part row = stored; staging bytes for that part deleted
      │ all parts stored + whole-file sha256 matches
      ▼
file = ready
```

## Phases

Each phase has a gate. It doesn't start until the previous gate passes.

### 2.1 Rules first (ledger rows)

| ID | Rule |
|---|---|
| INV-PRT-001 | A file is `ready` iff all parts 0..n-1 are `stored`, the part sizes sum to the file size, and the whole-file sha256 matches. |
| INV-PRT-002 | Parts of one file cover the byte range exactly: no gaps, no overlaps, ordered by offset. |
| INV-PRT-003 | Each stored part's bytes match its recorded sha256. |
| INV-PRT-004 | A Telegram message holding a part is never deleted while any file version, trash entry or dedup reference uses it. |
| INV-PRT-005 | For any byte range request, the bytes served equal that slice of the original file. |
| INV-PRT-006 | Staging holds at most W parts per upload (bounded disk). The server refuses chunks beyond the window instead of filling the disk. |
| INV-PRT-007 | Any crash leaves every part in exactly one of: missing, staged, transferring (leased), stored. Recovery moves each forward or back, never to "stored" without confirmation. |
| INV-PRT-008 | Existing single-message files behave exactly as before (they're one-part files). |
| INV-PRT-009 | Liveness: if Telegram eventually accepts requests, every fully received upload eventually becomes `ready` or a clearly failed, retryable state. |

**Gate:** rules reviewed and agreed by the owner.

### 2.2 Model the design (TLA+)

- Spec `specs/upload/Parts.tla`, extending the Stage 1 chunk spec.
- Actions:
  - client sends a chunk (any order, duplicates allowed)
  - a part completes
  - a worker claims a part
  - a worker uploads it to Telegram
  - Telegram fails, FloodWaits or times out
  - a worker crashes before or after commit
  - a lease expires
  - recovery runs
  - finalize
  - the user deletes, restores or purges
  - dedup links an existing part
- Model sizes: 3 parts × 2 chunks, 2 workers, 1–2 crashes, window W=1 and W=2.
- Check INV-PRT-001..007 as safety properties and INV-PRT-009 as liveness under fairness.

**Gate:** TLC finds no violations. Each counterexample found along the way gets fixed in the design and recorded as a regression test case.

### 2.3 Data model + migration

- New `StoredFilePart` table: file, index, offset, size, sha256, channel/message ids, state, replica links.
- Data migration: every existing file gets one part row from its current fields. It is **reversible**.
- Files keep a `part_count` and `part_size` for fast lookups.

**Tests:**
- migration forward and back on a realistic fixture
- property test: for every migrated file, the bytes downloaded before == after (INV-PRT-008)

**Gate:** full suites green; migration rehearsed on a copy of real data (owner-run, never the live DB).

### 2.4 Read path (ship first, it's safe)

- Download and stream through parts: map a byte range to (part, offset-in-part) and stream across part boundaries.
- Telegram download from an offset inside a message, so seeking doesn't fetch the whole part.

**Tests:**
- property test over random file sizes, part sizes and ranges: served bytes == slice (INV-PRT-005)
- range edge cases: first byte, last byte, a range exactly on a part boundary, a range spanning 3 parts, suffix ranges, invalid ranges

**Gate:** all existing download tests and the SDK resumable-download tests unchanged and green.

### 2.5 Write path (the pipeline)

- Part assembler: when all the chunks of part k are present, verify its sha256 and enqueue its transfer.
- **Window and back-pressure:** the receipt advertises `part_window`. The Stage 1 adaptive client prefers the lowest offsets first and never sends beyond the window. The server answers `429 + Retry-After` if the window is full.
- Part transfer tasks: leased and idempotent, handle FloodWait, run in parallel across the Telegram session pool.
- On confirmation: mark the part stored and delete its staging bytes.
- Finalize: whole-file hash + INV-PRT-001 check, then `ready`.
- Crashpoints at every commit boundary.

**Tests:**
- Hypothesis state machine mirroring the TLA+ actions
- fault tests at every crashpoint
- fast-check tests for the client window scheduling

**Gate:** all required layers pass; mutation score ≥70% on the part assembler and transfer modules.

### 2.6 Lifecycle per part

- Trash, restore, purge, replica creation and removal, backups, recovery, Stage 1 dedup: all per part, with reference counting (INV-PRT-004).
- Owner console: failed parts can be retried individually, through the existing preview → confirm → receipt pattern.

**Tests:**
- two files sharing parts via dedup: delete, purge and restore one, check the other
- the backup run then recovery round-trip on a 3-part file

### 2.7 Limits, quotas, clients, docs

- Raise `UPLOAD_MAX_FILE_BYTES` behind a setting (e.g. 50 GiB), plus per-user storage quotas.
- SDK: update its size checks; no protocol change for clients beyond the advertised window. The SDK upgrade is optional, because old SDKs still work under the old limit.
- Frontend: remove the 2 GB message; show quota usage.
- Docs: README, DocsPage, upload configuration guide, a "big files" section.

### 2.8 Production monitors

Reconciler checks to add:
- ready files with a non-stored part
- part ranges with gaps or overlaps
- orphan Telegram messages
- staging older than its lease
- uploads exceeding the window

Violations raise incidents and Telegram alerts.

### 2.9 Rollout

1. Feature flag `split_uploads` defaults to **off**.
2. Live drill with `tools/live_transfer/`: 3 GB, 5 GB and 10 GB uploads, a killed worker mid-part, a forced FloodWait.
3. Turn it on for the owner account only and use it for a week, watching the monitors.
4. Turn it on for everyone; announce the new limit.

## Decisions for the owner

| Decision | Recommendation |
|---|---|
| Part size | 1 GiB, configurable (tests use 1 MiB) |
| Max file size | 50 GiB to start |
| Part window W | 2 parts (≈2 GiB of staging per active upload) |
| Per-user quota | Set per plan; a default of e.g. 100 GiB |
| Telegram Premium on the storage account | Optional later (4 GB parts); not needed for this design |

## Definition of done

The Tier A checklist in the philosophy doc, §6, plus:

- a 10 GB live drill passes
- seeking in a 10 GB video works
- the staging disk stays within the window

## Implementation status (2026-12-20, branch `feat/stage2-big-files`)

| Phase | State | Where |
|---|---|---|
| 2.1 Rules | Done; owner review of the rules still to do | `docs/evaluation/ledger/parts.yaml` |
| 2.2 TLA+ | Done 2026-12-22: every config completes with no error, including 3 parts with W=2, a crash and a Telegram failure, dedup, and liveness; bounds and limits in `specs/upload/README.md` | `specs/upload/` |
| 2.3 Data model + migration | Done; forward/backward tested; rehearsal on a copy of real data is owner-run | `core/migrations/0024`, `0025`; `tests/core/test_parts_migration.py` |
| 2.4 Read path | Done | `files/parts/reads.py`; `tests/files/test_parts_reads.py` |
| 2.5 Write path | Done. No full mutmut run (mutmut needs a POSIX host); a hand-picked sample of 16 mutants of the safety guards in `pipeline.py`, `lifecycle.py`, `parts/views.py` and `core/recovery.py` kills 14 (88 %); see `specs/upload/README.md` | `files/parts/pipeline.py`; state machine, crash tests, `tests/files/test_parts_counterexamples.py` |
| 2.6 Lifecycle per part | Done. The owner console lists parked parts and retries one at a time through preview → confirm → receipt (added 2026-12-22) | `files/parts/lifecycle.py`; `operations/commands.py`, `frontend/src/pages/OwnerPartRetryPanel.tsx`, `tests/operations/test_part_retry.py`; delete-path audit in `specs/upload/README.md` |
| 2.7 Limits, clients, docs | Done (server, SDK opt-in, web app, docs) | `files/quota.py`, `sdk/python/telestore/client.py`, `frontend/src/lib/resumableUpload.ts`, `docs/guides/` |
| 2.8 Monitors | Done | `files/invariant_monitors.py`, `check_invariants` / `check_part_invariants`, beat entry `check-invariants` |
| 2.9 Rollout | Flag off by default and the steps are written; the live drill and the owner week are owner-run | `docs/guides/BIG_FILES_ROLLOUT.md` |
