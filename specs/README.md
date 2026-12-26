# Design models (Evaluation Philosophy, layer L2)

TLA+ models of TeleStore's concurrent and crash-prone designs, checked with the
TLC model checker. A model is checked *before* (or alongside) the code it
describes; the properties it proves are the `design:` entries of ledger rules in
`docs/evaluation/ledger/`, and `tools/check_invariant_ledger.py` fails if a ledger
rule names a property that no `.cfg` checks.

## Running

```sh
python tools/run_tlc.py                        # every model, compared with its EXPECT line
python tools/run_tlc.py --only Chunks.cfg      # one model
python tools/run_tlc.py --skip-nightly         # what CI runs on every push
```

CI (`checks.yml`, job `tlc`) runs every `<Spec>*.cfg` except those with a
`\* RUN: nightly` line; `evaluation-nightly.yml` runs them all. A new spec is
therefore checked on every push without editing the workflow: mark a config
nightly only if it takes more than a few minutes.

Each `.cfg` starts with `\* EXPECT: pass` or `\* EXPECT: violation <Property>`.
Configs that reproduce a known finding are kept on purpose: if a model of an old
bug stops failing, the model no longer describes the behaviour it was written for.

Requirements: Java 11+ and `tla2tools.jar` v1.7.4 (sha256
`936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`). CI downloads
and verifies the jar; locally `run_tlc.py` looks in `.tools/` next to or above the
repository, or uses `--java/--jar`, `JAVA`/`TLA2TOOLS_JAR`.

Stay on v1.7.4: its file has not changed since 2024-08-08. The TLA+ project keeps replacing
the v1.8.0 file (twice in the week of 2026-12-20), which stops CI at the sha256 check. To
change version, compare the file with the digest on the official release, run every model
with it, and update the sha256 here and in both workflows together. A newer jar also works
locally; it may leave ignored `*_TTrace_*` files next to a model that finds a violation.

Models by area: `upload/` (below), [`deletion/`](deletion/README.md) (trash, restore,
purge), [`sharing/`](sharing/README.md) (share links) and
[`session/`](session/README.md) (Telegram logins).

## upload/Chunks.tla - Stage 1 parallel chunk receipt and finalize

Models `files/parallel_chunks.py` and the resumable endpoints in `files/views.py`:
chunk requests as small processes (reserve with compare-and-swap on
`range_version`, write, commit), reservation leases, finalize (mark FINALIZING,
stage + hash + create the job under its idempotency key, link), checksum-mismatch
reset, misbehaving clients that send wrong bytes, and process crashes. The
version counter is modelled as "row unchanged since read" flags, so the state
space stays finite.

| Config | Purpose | Constants | Expect | Result (TLC 1.8.0, 2026-12-20, Core i7-6600U: 2 cores, 4 threads) |
|---|---|---|---|---|
| `Chunks.cfg` | main safety model (CI) | Size 2, 2 requests, 2 finalize calls, 1 crash, symmetry | pass | 8,221,141 states / 1,794,352 distinct, depth 54, 122 s |
| `ChunksLiveness.cfg` | progress for an honest client (CI) | Size 2, 1 finalize, 1 crash, fairness | pass | 66,794 / 19,044 distinct, depth 30, 15 s |
| `ChunksF1.cfg` | F-1: drop the lease assumption (CI) | lease may expire mid-write | violation `NoConcurrentOverlap` | 3,007 / 1,375 distinct, trace of 8 states, 5 s |
| `ChunksF2.cfg` | F-2: pre-fix reset (CI) | `ResetChecksVersion = FALSE` | violation `NoConcurrentOverlap` | 296,194 / 74,247 distinct, trace of 19 states, 10 s |
| `ChunksF1Safe.cfg` | what still holds without the lease assumption (nightly: `\* RUN: nightly`) | 2 finalize calls, 1 crash | pass | 30,358,857 / 6,240,390 distinct, depth 62, 327 s |

Passing models explore the same states on every run. For violations, the state
count at the moment TLC stops depends on how its worker threads interleave, so it
varies a little between runs; the counterexample length does not. Run history is in
`docs/evaluation/RESULTS.md`.

Properties: `TypeOK`, `RecordedBytesAreClientBytes`, `DuplicateNeverRewrites`,
`NoConcurrentOverlap`, `RecordedNeverRewritten`, `RecordedDisjoint`,
`FinalizeImpliesComplete`, `FinalizeImpliesHashMatch`, `InflightBounded`,
`AtMostOneJob`, `LinkedJobIsTheReceiptJob` (safety) and `EventuallyFinalized`
(liveness).

### Findings

**F-2 (real bug, fixed in 94c26ca).** Two finalize calls on the same receipt,
both of which see a checksum mismatch, each reset the receipt. The second reset
ran after the client had already started a new upload round, wiping a fresh
reservation, so two requests could write the same bytes at once. Counterexample
(19 states): r1 sends good bytes for [0,2), r2 sends bad bytes for [0,2) and
records them, r2 resends [0,1); f1 and f2 both start finalize and pass the
FINALIZING check; f1 stages, sees the mismatch and resets; r1 reserves [0,2);
f2 stages, sees the mismatch and resets again (wiping r1's reservation); r2
reserves [0,1) while r1 still writes -> `NoConcurrentOverlap` fails. The fix
makes the reset compare `range_version` with the version the finalize call set.
The model checks the fixed behaviour with `ResetChecksVersion = TRUE` (`Chunks.cfg`),
and `tests/files/test_eval_chunk_regressions.py` reproduces the bug against the
real code (it failed before the fix).

**F-1 (design assumption, accepted).** The reservation lease
(`UPLOAD_RESUMABLE_CHUNK_LEASE_SECONDS`, default 120 s) must outlive the write.
Counterexample (8 states): r1 reserves [0,1), the lease expires, r2 reserves
[0,2) while r1 is still writing. A stalled writer can then overwrite recorded
bytes. `ChunksF1Safe.cfg` shows that even then finalize never accepts wrong
bytes (`FinalizeImpliesHashMatch`), there is at most one job, and the right job
is linked; the client retries after a checksum mismatch. `tests/files/test_eval_chunk_faults.py`
pins the same consequence down in the real code.

**L-1, L-2 (liveness assumptions surfaced by TLC).** `EventuallyFinalized`
first failed twice: (L-1) a write may fail forever (disk full), and (L-2) if
leases keep expiring between write and commit, two requests can starve each
other indefinitely. Neither is a bug; they are the conditions progress depends
on. The liveness model states them: strong fairness on `Write` (the disk
eventually has room) and `LeaseCoversCommit` (a lease outlives write *and*
commit). A third run showed that a client that keeps resending overlapping
chunks can keep its own upload from completing, so the liveness promise is made
to a client that sends only missing bytes (`HonestNext`).

**M-1 (modelling error, kept as a lesson).** The first version compared a
snapshot of the row instead of a version counter and recycled reservation
tokens; TLC found an ABA counterexample (645k distinct states, depth 13). The
real code is immune because `range_version` only increases. The model now uses
"unchanged since read" flags. Lesson: model the mechanism the code uses, not a
simplification that looks equivalent.

Scale note: a Size 3 run without symmetry (before the F-2 fix) also found F-2,
but needed 11.5 M distinct states and 7 minutes; CI uses Size 2.

### What the model does not cover

Telegram delivery after the job exists (Stage 1 stops at job creation), the
sequential (non-parallel) receipt mode, receipt expiry, and the SDK/browser
schedulers. Those are covered by tests (L3-L6) and backlog items in
`docs/evaluation/BACKLOG.md`.

## upload/Parts.tla and upload/PartRanges.tla - Stage 2 split uploads

See [upload/README.md](upload/README.md): the models, their results, the state reduction
that makes them finish, the ablation configs (`Parts_Bug_*.cfg`) and what is not covered.
