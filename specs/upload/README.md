# Upload specifications (TLA+)

| Spec | What it models | Ledger rules |
| --- | --- | --- |
| `Parts.tla` | Stage 2 split uploads: chunks in any order, the part window, part completion, the in-order whole-file hash, leased worker transfers, Telegram failure / FloodWait / timeout with unknown outcome, worker crashes, lease expiry (optionally hostile), recovery by operation token, finalize, abandonment, trash / restore / purge, an optional dedup-linked second file, and the three-step guarded deletion of Telegram messages. | INV-PRT-001, 002, 003, 004, 006, 007 (safety), 009 (liveness) |
| `PartRanges.tla` | The byte arithmetic of the read path: a part layout tiles the file, a range request maps to per-part segments whose concatenation is exactly the requested slice, and a one-part file is served unchanged. | INV-PRT-002, 005, 008 |

Action names in `Parts.tla` are the rule names of the Hypothesis state machine
in `tests/files/test_parts_state_machine.py` and the function names in
`files/parts/pipeline.py` (`ClaimPart` = `claim_part`, …). Each TLA+ action is
one atomic step; in the code each is one compare-and-swap `UPDATE`, or one
transaction. Two steps need a lock to stay atomic with respect to each other
on PostgreSQL: `RecoverPart` (adopting a found message) and `CheckOrphan` (the
deleter's reference check) both lock the part row named by `PartOrphan.part`.

## Running

From this directory (Java 11+ and `tla2tools.jar`):

```sh
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -config Parts_W1.cfg Parts.tla -workers auto
```

| Config | Model | Result (2026-12-20 re-run, 3 workers) | Distinct states | Depth | Time |
| --- | --- | --- | ---: | ---: | --- |
| `PartRanges.cfg` | sizes ≤ 12, part sizes ≤ 5, every range (constant-level check) | No error | 1 | 1 | 15 s |
| `Parts_Chunks.cfg` | 3 parts × 2 chunks in any order, W = 1, 1 worker, no faults, one corrupt chunk | No error | 5,691 | 38 | 14 s |
| `Parts_Small.cfg` | 2 parts × 1 chunk, 2 workers, W = 1, 1 crash, 1 failure, ≤ 3 messages, hostile leases (the ablation baseline) | No error | 2,724,182 | 47 | 8 min 47 s |
| `Parts_W1.cfg` | 3 parts × 1 chunk, 2 workers, W = 1, 1 crash, 1 Telegram failure, ≤ 4 messages, hostile lease expiry | **Not re-run.** Last complete run 2026-12-19 (No error, 79,582,896 distinct, depth 58, 1 h 51 min), possibly on a slightly earlier draft of `Parts.tla` | | | |
| `Parts_W2Faults.cfg` | 2 parts × 1 chunk, 2 workers, **W = 2**, 1 crash, **1 failure**, ≤ 3 messages, hostile leases | **Incomplete, no error.** Stopped at 40,091,656 distinct states (221 M generated), BFS depth 34, 5.49 M states still queued, after ~3 h 10 min | ≥ 40,091,656 | ≥ 34 | stopped |
| `Parts_W2.cfg` | 3 parts × 1 chunk, 2 workers, **W = 2**, 1 crash, **no failures**, ≤ 4 messages, hostile leases | **Not run** (wrap-up) | | | |
| `Parts_CorruptDedup.cfg` | 2 parts, W = 1, corrupt chunk, dedup-linked second file, hostile leases | **Not completed.** A 2026-12-20 run (2 workers) reached 31.6 M distinct states, depth 38, 5.2 M queued, no error, then stalled when the machine slept and was stopped | ≥ 31,615,493 | ≥ 38 | stopped |
| `Parts_Live.cfg` | liveness `UploadsComplete` under weak fairness: 2 parts, W = 1, 1 crash, 1 failure, corrupt chunk | **Not run** (wrap-up) | | | |

Worker symmetry (`SYMMETRY WorkerSymmetry`) is used for safety runs only; it
is unsound for liveness, so `Parts_Live.cfg` does not use it.

### What is and is not model-checked (honest summary)

Fully checked with no error: the range arithmetic, chunk order with a corrupt
chunk, and the W = 1 window with a crash, a Telegram failure and hostile lease
expiry (2 parts on 2026-12-20; 3 parts on 2026-12-19). **W = 2 is not yet
fully checked in any configuration.** Breadth-first search explores every
behaviour up to the depth it reaches, so the stopped runs show that no
safety property is violated in any behaviour of at most 33 steps (W2Faults)
or 37 steps (CorruptDedup); the full runs need longer than this session
allowed on this machine (4 cores, 8 GB, shared with other work; the runs slow
down sharply under memory pressure).

Why W = 2 is split into two configs: with W = 2 and a Telegram failure, the
3-part model (the original `Parts_W2.cfg`) had 17.5 M distinct states and a
growing queue after one hour at depth 26, and was judged not to finish in
reasonable time here. So `Parts_W2.cfg` now drops failures (`MaxFailures = 0`)
and keeps 3 parts, and `Parts_W2Faults.cfg` keeps the failure with 2 parts.
Together they cover "W = 2 with 3 parts" and "W = 2 with a failure"; the
combination of 3 parts, W = 2 and a failure is not covered by any config.
These and W1, CorruptDedup and Live should run to completion in the nightly
TLC job (a machine with more memory; `-Xmx` 8 GB or more and a disk-backed
metadir).

### Abstractions (stated honestly)

- Bytes are abstracted to chunk ids plus one "corrupt" flag per part.
- Recovery's lookup by operation token is perfect in the model. In the code a
  missed lookup can only lead to a second send; the duplicate carries the same
  token and is queued for deletion by `queue_duplicates` once the part is
  stored or the upload ends.
- Part sizes are equal in `Parts.tla`; unequal last parts and all range
  arithmetic are checked in `PartRanges.tla` and by property tests
  (`tests/files/test_parts_reads.py`).
- The models are small (2–3 parts, 2 workers, one crash, one failure). They
  check every interleaving of those, not large files.

## Counterexamples and design fixes

### 1. Recovery adopts a message a deleter has already cleared (found while designing; confirmed by TLC)

The first design let a worker that lost its lease queue its message for
deletion, and let recovery adopt any message carrying the part's token. TLC
finds the race in 12 steps (`Parts.tla` with the `m \notin orphans` guard
removed from `Adoptable`; 1,184 distinct states, small config below):

1. `ClaimPart(w1, 0)`, `TelegramUpload(w1)` — message 1 holds part 0.
2. `ExpireLease(0)` — the worker is slow; its lease runs out.
3. `CommitPart(w1)` fails (lease lost) → `QueueLostMessage(w1)` queues message 1.
4. `ClaimOrphan(1)`, `CheckOrphan(1)` — nothing references message 1 yet: cleared.
5. `RecoverPart(0)` — finds message 1 by token and marks part 0 *stored* on it.
6. `DeleteOrphan(1)` — deletes the message a stored part now points at.
   **NoReferencedMessageDeleted (INV-PRT-004) is violated.**

Fix: recovery never adopts a message that has a queued, claimed or deleted
`PartOrphan` row (`pipeline._orphan_blocked`); a part that would have adopted
it goes back to *staged* and is sent again. In the code the orphan check and
the adoption run under the part-row lock that the deleter also takes.

### 2. A deleter that trusts the queue (ablation of the reference re-check)

With the deleter's reference re-check removed (`CheckOrphan` always clears),
TLC finds a different 12-step trace even with fix 1 in place: recovery adopts
message 1 *before* the losing worker queues it (`RecoverPart` precedes
`QueueLostMessage`), so the queue entry is stale by the time it is processed.
Fix (already in the design): the deleter re-checks every reference after
claiming the row, and resolves the row as `referenced` instead of deleting.
Both guards are needed; neither alone is enough.

### 3. Staging dropped before the part is folded into the whole-file hash (ablation)

Without `p < cursor` in `DropStaging`, TLC reaches in 7 steps a state where
part 0 is stored and its staging bytes are gone while the hash cursor is still
0, so the whole-file SHA-256 can never be completed (`CrashSafeStates`,
INV-PRT-007). Fix: staging is deleted only once the part is stored *and*
hashed (`pipeline.drop_staging`).

### 4. Chunks accepted beyond the window (ablation)

Without `p < Base + W` in `ReceiveChunk`, two parts hold bytes with W = 1 after
2 steps (`WindowBound`, INV-PRT-006). Fix: the server refuses such chunks with
429 `part_window_full`.

### 5. The lease check in CommitPart is not a safety mechanism (ablation, no counterexample)

Replacing the lease check in `CommitPart` by "the part is not yet stored"
still passes every safety property (472,220 distinct states, depth 45). The
compare-and-swap on the part's state is what keeps INV-PRT-001..007; the
lease only decides who may *send*, which bounds duplicate sends. The code
keeps the lease check (it avoids storing a part twice and is what the
recovery path relies on to know nobody is sending), but no safety argument
depends on it.

### Regression tests for the counterexamples

`tests/files/test_parts_counterexamples.py` replays counterexample 1 (a
deleter that is slow between its reference check and the delete call, with
recovery running in the gap) and counterexample 3 (part 1 stored before
part 0 is hashed) against the real pipeline. Counterexample 2 is
`test_orphan_queued_for_a_message_a_split_part_now_uses_is_kept` and
counterexample 4 is `test_chunk_beyond_window_is_refused_with_retry_after`.
Writing the first one exposed a bug in the test double: `FakeTelegram.find`
built `FoundMessage` with its fields in the wrong order, so the size never
matched and no test had ever exercised recovery *adopting* a found message.
It is fixed; the state machine and crash tests now take that path too.

### Mutation sample (2026-12-20)

mutmut does not run on Windows, so instead of a full run, 16 hand-picked
mutants of the safety guards were applied one at a time and the Stage 2 tests
run against each (script kept outside the repository). Before this round's
new tests 9 would have been killed; five survivors showed real gaps and now
have tests that kill them (counterexample 1 and 3 replays, a Telegram message
of the wrong size, staging bytes changed after verification, replica removal
with a missing primary; each checked against its mutant). Two survive:
"trash entries not counted as references" is equivalent (every file has a
part row, which `message_references` also checks), and "finalize with an
incomplete hash" is a defensive check that cannot fail while
`hash_cursor == part_count`. Result: 14 of 16 killed (88 %), both
survivors explained. This is a sample of the guards, not a module-wide
mutation score.

### Found by the tests rather than by TLC

- *Crash after finalize committed* (`file_finalize_after_commit`): the file
  was ready but the receipt's staging directory was never removed, because the
  pump treated a completed receipt as done. Fix: the pump and the sweeper clean
  up completed receipts that still have a staging path.
- *Duplicate messages after a late timed-out send*: a send whose outcome was
  unknown could publish after recovery had looked and sent the part again,
  leaving an unreferenced duplicate. Fix: `queue_duplicates` searches by token
  for every part sent more than once, at finalize and at clean-up.

How the ablations were run: copy `Parts.tla` and apply the one-line change
named above, then run it with `Parts_Small.cfg` (2 parts × 1 chunk, workers
`{w1, w2}`, W = 1, 1 crash, 1 failure, ≤ 3 messages, no corruption or dedup,
hostile leases, worker symmetry). The unmodified spec passes this config:
2,724,182 distinct states, depth 47, 4 min 4 s.

## Delete-path audit (INV-PRT-004)

Every code path that deletes, or can delete, a Telegram message, checked on
2026-12-20. "Guarded" means the message is deleted only after
`pipeline.message_references` finds no live/trashed file, part, part replica,
file replica, legacy backup field or active upload still using it.

| Path | File:function | How it deletes | Guard | Test |
| --- | --- | --- | --- | --- |
| Split deleter (the only one for parts) | `files/parts/pipeline.py:delete_orphan` / `delete_orphans` | claim `PartOrphan` row, re-check references under the part-row lock, delete, confirm with `inspect` | reference re-check after claim | `test_parts_lifecycle.py::DeletePathAuditTests::test_orphan_queued_for_a_message_a_split_part_now_uses_is_kept`, state machine, crash tests |
| Periodic sweeper | `files/tasks.py:sweep_split_uploads` → `delete_orphans` | as above | as above | crash tests drain the queue |
| Purge, multi-part file | `core/recovery.py:purge` → `files/parts/lifecycle.py:purge_parts` → `_delete_now` | queues every part and part-replica message with `purged_at` in one transaction, then the guarded deleter | as above; a message another file uses ends `referenced` | `test_purge_keeps_a_message_another_file_still_uses`, `test_purge_keeps_a_message_a_trashed_file_still_uses` |
| Purge, one-part (legacy) file | `core/recovery.py:purge` | direct `delete_message_via_user_client` | `ensure_unshared` before any deletion; refuses the whole purge | `LegacyDeletionGuardTests::test_legacy_purge_refuses_a_message_another_file_uses` |
| Replica removal, multi-part file | `core/recovery.py:remove_replica` → `lifecycle.remove_part_replicas` | queue + guarded deleter, only after every primary is verified | as above | `test_replica_removal_deletes_only_the_copies`, `test_split_replica_removal_keeps_a_copy_another_file_uses` |
| Replica removal, one-part file | `core/recovery.py:remove_replica` | direct delete | `ensure_unshared` | `test_legacy_replica_removal_refuses_a_message_another_file_uses` |
| Purge from the command line | `core/management/commands/recovery.py` (`purge`) | calls `recovery.purge` | as above | (same code) |
| Purge over HTTP | `files/recovery_views.py:permanently_delete_file` | calls `recovery.purge` | as above | `tests/core/test_recovery.py` |
| Replica removal over HTTP | `files/recovery_views.py:delete_replica` | calls `recovery.remove_replica` | as above | (same code) |
| Queue only (never delete in place) | `pipeline.commit_part` (lease lost, size mismatch), `recover_part`, `queue_duplicates`, `cleanup_abandoned`, `lifecycle.copy_parts_to` (invalid copy), `lifecycle.restore_parts` (unverifiable copy) | `queue_orphan` | the deleter's re-check | state machine, crash tests |

Paths that delete nothing in Telegram: soft delete / trash (`recovery.soft_delete`,
`StoredFile.delete`), restore, backup runs (`recovery.backup_file`), dedup
(`files/dedup.py` is a skip check; no two files share a message through it),
staging clean-up (`core/tasks.py`, `pipeline.drop_staging`, local disk only),
owner console commands (`operations/commands.py`, retry only). There is no
automatic recycle-bin expiry task: expired trash is purged only by the HTTP
endpoint or the management command above. `files/views.py` imports
`delete_message_via_bot` and `delete_message_via_user_client` but no longer
calls them. `tools/live_transfer/drill.py:remove_channel` deletes only the
disposable QA channel the drill created (identity-checked).

Residual risk (not a code path, recorded for the owner): the legacy one-part
deletions check references and then delete without a lock, so a reference
created in between would not be seen. Nothing in the code creates a new
reference to an existing message except `recovery reconcile --message-id`,
an operator command that points a replica at a message id the operator names.

## Run log

- 2026-12-19: `PartRanges.cfg` — no error (1 distinct state). A mutated
  version (segment length off by one) fails `Correct`.
- 2026-12-19: `Parts_Chunks.cfg` — no error; 13,822 states generated, 5,691
  distinct, depth 38.
- 2026-12-19: `Parts_W1.cfg` — no error; 480,556,161 states generated,
  79,582,896 distinct, depth 58, 1 h 51 min.
- 2026-12-19: small ablation config, unmodified spec — no error; 14,372,883
  generated, 2,724,182 distinct, depth 47.
- 2026-12-20: re-run (3 workers, `-Xmx2500m`): `PartRanges.cfg` no error
  (1 distinct, 15 s); `Parts_Chunks.cfg` no error (13,822 generated, 5,691
  distinct, depth 38, 14 s); `Parts_Small.cfg` no error (14,372,883
  generated, 2,724,182 distinct, depth 47, 8 min 47 s); `Parts_W2Faults.cfg`
  stopped without error at 221,127,413 generated / 40,091,656 distinct,
  depth 34, 5,486,340 queued. `Parts_CorruptDedup.cfg` (2 workers) stopped
  without error at 31,615,493 distinct, depth 38. `Parts_W2`, `Parts_Live`
  and `Parts_W1` were not run in this session.
