# Evaluation results: evidence log

What was run, on what, and what it found. Each run adds a dated section; older
sections are never rewritten, only corrected with a visible note. The method is
[PHILOSOPHY.md](PHILOSOPHY.md); how to reproduce each number is [HOW-TO.md](HOW-TO.md).

Wording follows the philosophy's honesty rule: **proven** means TLC exhausted the
stated finite model; **tested** means generated or example tests passed;
**observed** means a monitor or a run saw it. Nothing here claims "bug-free".

---

## Run 1: Stage E foundation, applied to Stage 1 (parallel resumable chunks)

| | |
|---|---|
| Date | 2026-12-20 |
| Branch / commit | `feat/stage-e-evaluation`, numbers taken at `4168578` (code under test unchanged since `94c26ca`, the F-2 fix) |
| Machine | Windows 10 Pro 19045, Intel Core i7-6600U (2 cores, 4 threads), shared with other jobs during the run, so timings are pessimistic |
| Python | 3.11.1 (Django 5.2.20, Hypothesis 6.177.1) |
| Node | 24.11.1 (Vitest 5.1.2, fast-check 4.11.1, Stryker 10.2.0) |
| TLA+ | TLC from `tla2tools.jar` v1.8.0 (sha256 `b6cd3c35…6da6f7`, verified), OpenJDK 21.0.13 |

### Scope

Stage 1 is the parallel resumable chunk upload: `files/parallel_chunks.py`, the
resumable endpoints in `files/views.py`, the SDK and browser adaptive
controllers (`sdk/python/telestore/adaptive.py`, `frontend/src/lib/adaptiveUpload.ts`)
and the browser resumable engine. The 11 seed rules were written down and
checked where a layer already applies; Stage 1 added 11 rules (`INV-CHK-001`…`008`,
`INV-ADP-001`…`003`).

### Suites (L3 and everything tagged)

| Suite | Before Stage E | Now |
|---|---|---|
| backend + SDK `python -m pytest -q` (SQLite) | 597 passed, 12 skipped (+ 8 crashpoint unit tests) | 684 passed, 13 skipped, 1 xfailed (S-1), 75 subtests |
| SDK alone (`sdk/python`) | n/a | 140 passed |
| frontend vitest | 119 tests / 21 files | 135 tests / 25 files passed; `tsc --noEmit`, eslint and the vite build clean |

Skips: PostgreSQL-only tests (run in CI), and the transcript *recorder*, which
needs an old SDK source directory.

### L1: the ledger

22 rules: 15 Tier A, 7 Tier B, none retired. By area: uploads 9 A + 5 B (Stage 1
adds 11 of these), compat 2 A, deletion 2 A, access 1 A, sharing 1 A,
observability 1 B, operations 1 B. 60 test tags; 0 escapes recorded.
`python tools/check_invariant_ledger.py`: **OK, 0 errors, 0 warnings**.

```
ID           Tier Status   Design   Tests  Monitor                              Layers
--------------------------------------------------------------------------------------
INV-ACC-001  A    active   planned      1  planned                              L3
INV-ADP-001  B    active   -            6  -                                    L3,L4
INV-ADP-002  B    active   -            5  -                                    L3,L4
INV-ADP-003  B    active   -            5  -                                    L4
INV-CHK-001  A    active   2            4  completed_receipts_match_job         L2,L4,L5,L9
INV-CHK-002  A    active   2            3  completed_receipts_match_job         L2,L3,L4,L5,L9
INV-CHK-003  A    active   2            3  receipt_ranges_well_formed           L2,L3,L4,L5,L9
INV-CHK-004  A    active   1            3  receipt_ranges_well_formed           L2,L4,L5,L9
INV-CHK-005  A    active   planned      3  planned                              L4,L5,L6
INV-CHK-006  B    active   1            3  -                                    L2,L4,L5
INV-CHK-007  A    active   2            2  one_job_per_receipt                  L2,L4,L5,L9
INV-CHK-008  B    active   1            3  finalizing_receipts_not_stuck        L2,L4,L5,L9
INV-CMP-001  A    active   planned      1  planned                              L5,L6
INV-DEL-001  A    active   planned      1  no_purge_before_recovery_deadline    L5,L9
INV-DEL-002  A    active   planned      1  trashed_files_have_recovery_deadline L5,L9
INV-OBS-001  B    active   -            1  -                                    L3
INV-OPS-001  B    active   -            1  -                                    L3
INV-SHR-001  A    active   planned      1  planned                              L3
INV-UPL-001  A    active   1            3  completed_receipts_match_job         L2,L4,L5,L9
INV-UPL-002  A    active   1            3  one_job_per_receipt                  L2,L5,L9
INV-UPL-003  A    active   planned      2  successful_jobs_have_files           L5,L9
INV-UPL-004  A    active   2            5  finalizing_receipts_not_stuck        L2,L4,L5,L9

22 rules (22 active, 0 planned, 0 retired); 60 tagged tests

Layer coverage of active rules (% of rules with at least one check in that layer):
  Tier  Rules     L2     L3     L4     L5     L6     L9
  A        15    53%    27%    53%    87%    13%    73%
  B         7    29%    57%    71%    29%     0%    14%
  C         0      -      -      -      -      -      -

OK
```

Layer coverage counts only tests tagged with a rule ID (see limits). Tier A rules
still without a model or monitor have `planned:` entries in `BACKLOG.md`.

### L2: TLC (run fresh for this log)

`python tools/run_tlc.py --json …` on `specs/upload/Chunks.tla`, every config, `-workers auto`:

| Config | Expected | Result | States generated | Distinct states | Depth / trace | Time |
|---|---|---|---|---|---|---|
| `Chunks.cfg` (main safety, CI) | pass | **pass** | 8,221,141 | 1,794,352 | depth 54 | 122 s |
| `ChunksLiveness.cfg` (progress, CI) | pass | **pass** | 66,794 | 19,044 | depth 30 | 15 s |
| `ChunksF1.cfg` (lease assumption dropped, CI) | violation `NoConcurrentOverlap` | **violation, as expected** | 3,007 | 1,375 | trace of 8 states | 5 s |
| `ChunksF2.cfg` (pre-fix design, CI) | violation `NoConcurrentOverlap` | **violation, as expected** | 296,194 | 74,247 | trace of 19 states | 10 s |
| `ChunksF1Safe.cfg` (what holds without the lease, nightly) | pass | **pass** | 30,358,857 | 6,240,390 | depth 62 | 327 s |

Proven for these models: the 11 safety properties (`TypeOK`,
`RecordedBytesAreClientBytes`, `DuplicateNeverRewrites`, `NoConcurrentOverlap`,
`RecordedNeverRewritten`, `RecordedDisjoint`, `FinalizeImpliesComplete`,
`FinalizeImpliesHashMatch`, `InflightBounded`, `AtMostOneJob`,
`LinkedJobIsTheReceiptJob`) and the liveness property `EventuallyFinalized`.
Counterexamples found by TLC while the model was written: F-1, F-2, L-1, L-2 and
M-1 (see Findings). Passing models give identical counts on every run; for the two
violation configs the count at the moment TLC stops varies slightly with thread
timing (the counterexample length does not).

### L4: property and stateful tests

| Suite | What it generates | CI setting | Deep run today | Failures |
|---|---|---|---|---|
| `tests/files/test_eval_chunk_machine.py` (Hypothesis `RuleBasedStateMachine`, action names from `Chunks.tla`) | interleaved chunk reservations, writes, commits, duplicate and wrong-byte chunks, finalize, lease expiry within the lease assumption; the real views and `parallel_chunks` against an independent model, all chunk invariants checked after every step | `ci`: 60 runs of up to 25 steps, derandomized (65 s) | not run locally (estimated over an hour at the `nightly` profile on this laptop; the nightly job runs it) | 0 |
| `sdk/python/tests/test_eval_adaptive_properties.py` (Hypothesis) | random controller options and event scripts (successes of any size and time, failures, timeouts, 429 with any Retry-After) | 200 examples per property | `nightly`: 5,000 examples per property, 4 properties, 20,000 passing (163 s) | 0 |
| `frontend/tests/evaluation/adaptiveProperties.test.ts` (fast-check, fixed seed) | the same for the browser controller | 200 / 200 / 1,000 runs | 2,000 / 2,000 / 10,000 runs | 0 |
| `frontend/tests/evaluation/resumableEngine.test.ts` (fast-check, fixed seed) | file sizes, chunk limits, parallelism, injected network/5xx/429 failures, a "stale tab" recording ranges during the upload; the real browser engine against an in-memory server | 40 runs | 2,000 runs (all 4 evaluation files: 343 s) | 0 |
| INV-ADP-002 differential fixture | 60 seeded scenarios, 3,355 events: 30 arbitrary scripts and 30 on a simulated link with shared capacity and capacity drops | replayed through the TypeScript controller on every run | — | 0 decision differences; decisions exercised: 54 probes, 19 rejected probes, 3 latency rises, 70 backoffs |

Hypothesis and fast-check found **no failures** in this run. The deep runs first
failed on **time limits only** (2 min for the engine property, vitest's 5 s
default for the controller properties): the nightly job would have gone red for
that reason, not for a property. The limits now scale with the run count.

Why so few finds: the Stage 1 code had already been through review, and the
one design bug was found earlier by TLC (F-2). The state machine checks the code
against the same rules, so it confirms the fixed design is what the code does; it
also respects the lease assumption, so it cannot reproduce F-1 (pinned by a
dedicated test instead).

### L5: crash everywhere

There are 8 registered crashpoints, all in `files/views.py`:
`chunk_reserved_before_write`, `chunk_written_before_commit`,
`chunk_committed_before_response`, `sequential_chunk_appended_before_commit`,
`finalize_marked_before_staging`, `staging_written_before_job`,
`finalize_staged_before_link`, `finalize_linked_before_cleanup`.

`tests/files/test_eval_chunk_faults.py` crashes a parallel upload at each of the
7 points on its path, and a sequential upload at each of the 5 points on its path.
After each crash the process "restarts", the client resumes and finalizes, and
the receipt invariants are checked. All 12 crash runs recover with the right bytes
and exactly one job. A further test fails if a registered crashpoint is not reached
by any fault test (it passes: 8 of 8 reached).

### L6: SDK transcript replay

Released SDK 0.2.2 and 0.2.3 were each recorded running 7 flows (small upload,
resumable large upload, status, download, list, share, trash and restore): 39
HTTP exchanges per version. Every run replays all 78 against today's server and
checks status codes, every JSON field the old client read, and downloaded bytes.
Result: all replay unchanged. A control test removes one response field and
confirms the replay notices.

### L7: mutation testing

Bar: 70% of mutants detected (PHILOSOPHY.md section 6). Score = (killed + timed out) / all mutants.

| Module | Tool | Mutants | Score | Status |
|---|---|---|---|---|
| `frontend/src/lib/adaptiveUpload.ts` | Stryker 10.2.0 (`npx stryker run`) | 260 | first run **90.0%** (217 killed, 17 timed out, 26 survived); after the new tests **97.7%** (229 killed, 25 timed out, 6 survived) | above the bar |
| `sdk/python/telestore/adaptive.py` | ad-hoc AST mutator (see below), **not mutmut** | 156 | first pass 89.7% (140 of 156); after the new tests **93.6%** (146 of 156) | above the bar, with the caveat below |
| `files/parallel_chunks.py` | mutmut 3.10.0 (nightly CI only) | 330 | **82.4%** (272 killed, 58 survived), run of 2026-12-26 | above the bar |

**Why there is no mutmut number.** mutmut 3 needs `fork`, which native Windows
lacks, and the WSL distribution on this machine has neither `pip` nor `venv` and
timed out repeatedly while starting. `setup.cfg` and the nightly workflow are in
place, but have not run yet (nothing was pushed). As a stand-in for the SDK
controller only, a small script applied mutmut-style mutations to the AST of
`adaptive.py` one at a time (arithmetic and comparison operator swaps, `and`/`or`,
dropped `not`, constants +1, strings changed, `return x` to `return None`) and ran
the four SDK test files that exercise it (Hypothesis at the `dev` profile). Four
generated mutants were no-ops (`return None` to `return None`) and are excluded.
This number is indicative, not comparable with mutmut's. `parallel_chunks.py` was
not mutated locally: its tests take about 5 minutes a run on this machine, so
about 150 mutants would take most of a day.

**What the survivors taught us.** The first runs found gaps that the new tests
`frontend/tests/evaluation/adaptiveEdges.test.ts` and
`sdk/python/tests/test_eval_adaptive_edges.py` now close, in both languages:
the latency-rise rule could be changed to use total instead of mean latency, or
to ignore whether throughput rose, without any test noticing; progress-speed
sampling could sample every call or multiply instead of divide; `nextChunkSize`
ignored its argument without failing a test; the inclusive 2 s / 5 s chunk-time
bounds, the latency step size, the 64 KiB alignment exception, the default 16 MiB
maximum, an empty acknowledgement, the initial backoff and the browser clock's
seconds unit were unchecked.

**Remaining survivors and why they stay.**

| Where | Mutant | Why it is left |
|---|---|---|
| TS 155/157, Py 148/155/156 | `<` to `<=` (or `>` to `>=`) on the 10% gain and 1.5x latency thresholds | Differ only when a float product is exactly equal; not reachable with measured rates |
| TS 156 | `lastTput !== null` forced true | `lastTput` is null only on the first decision, when there is no latency baseline yet, so the rule cannot fire either way (equivalent) |
| TS 222 (3), Py 218 | the `speed <= 0` half of the ETA guard | speed is never negative and 0 is already caught by `!speed` (equivalent) |
| Py 218 | `speed <= 0` to `speed <= 1` | ETA would be unknown below 1 byte/s instead of absurdly large; harmless |
| Py 161 | `lat < baseline` to `<=` | assigns the same value (equivalent) |
| Py 90 (3) | the `>= 128 KiB` alignment guard (`>`, `/ 2`, `* 3`) | values below 128 KiB occur only when the maximum is below 1 MiB, where the chunk always equals the maximum and the second condition is false (equivalent) |
| Py 67 | `max(1, chunk_max)` to `max(2, ...)` | differs only for a server maximum of 0 or 1 byte; not worth a test |

Timeouts count as detected (Stryker's rule). Most are mutants that make a
simulation loop forever; on this loaded machine some may be slow rather than
looping, so the 97.7% is an upper estimate. The first Stryker run timed out in its
initial test run for that reason, which is why `vitest.stryker.config.js` raises
the timeout and leaves out the component tests.

### L9: production monitors

`core/invariant_monitors.py` registers read-only monitors, run by
`python manage.py check_invariants` (deduplicated `OperationalAlert`s, `--json`,
`--no-alerts`): `completed_receipts_match_job`, `receipt_ranges_well_formed`,
`one_job_per_receipt`, `finalizing_receipts_not_stuck`, `successful_jobs_have_files`,
`no_purge_before_recovery_deadline`, `trashed_files_have_recovery_deadline` and
`staging_orphans`. Each is tested against a seeded violation and a clean database.
They are not yet scheduled in production; that is a deployment step, not done here.

### Findings

Every bug, counterexample and accepted assumption found in this run.

| ID | What | Severity | Found by | Status |
|---|---|---|---|---|
| **F-2** | Two concurrent finalize calls that both saw a checksum mismatch each reset the receipt. The second reset landed after the client had started a new round, wiping fresh progress and a live reservation, so two requests could write the same bytes at once (`INV-CHK-003`). Never accepted wrong bytes: the digest still rejects them. | Medium: lost progress and a broken concurrency rule under a rare race; no data corruption reached a job | L2, TLC on `Chunks.tla` (19-state counterexample), then reproduced against the real code by `tests/files/test_eval_chunk_regressions.py` (fails before the fix) | **Fixed** in `94c26ca`; `ChunksF2.cfg` keeps the old design as a regression model |
| **F-1** | The reservation lease (default 120 s) must outlive the chunk write. If a writer stalls past its lease, a second request can reserve and record the same bytes, and the stale writer can then overwrite them. | Low (accepted): finalize's sha256 rejects the result and the client resends; at most one job; the right job linked (`ChunksF1Safe.cfg`, proven for the model) | L2, TLC (`ChunksF1.cfg`, 8 states); pinned in the real code by `test_a_stale_writer_is_caught_by_the_finalize_digest` | Accepted design assumption, written into `INV-CHK-003`'s note |
| **F-3** | A crash after the staged copy is written but before its job row commits leaves a staged file nothing references. The retry stages a new copy and succeeds. | Low: disk space only | L5, crashpoint `staging_written_before_job` | **Fixed** 2026-12-22: `core.tasks.cleanup_abandoned_staging` removes copies that still carry their write marker (`tests/core/test_abandoned_staging.py`) |
| **D-1** | Three non-standard `Retry-After` values parse differently in the SDK and the browser: `0x10` (browser 16, SDK none), `1_000` (SDK 300, browser none), `٣` (Arabic-Indic 3: SDK 3, browser none). | None in practice: none is a valid RFC 9110 delay and TeleStore's server sends plain integers | L4, the INV-ADP-002 differential fixture | Accepted; pinned in `adaptiveDifferential.test.ts`, so any new difference fails |
| **S-1** | Un-sharing a file does not bump `share_version`. If the owner later shares again with the **same absolute `expires_at`**, a link issued before the revocation works again (`INV-SHR-001`). | Medium (security): a revoked link comes back to life; needs the owner to re-share with the identical expiry and the holder to still have the old link | L4/L3 adversarial seed-rule test `tests/evaluation/test_seed_rules.py` (kept as a strict `xfail`, so it fails loudly once fixed) | **Fixed** 2026-12-22: any change to a public share raises `share_version` under a row lock; the `xfail` is gone and `specs/sharing/LinksS1.cfg` keeps the old design as a regression model |
| L-1, L-2 | Liveness needs two stated conditions: a write eventually succeeds (disk eventually has room), and a lease outlives write and commit. Without them TLC shows uploads that never finish. A client that keeps resending overlapping chunks can also starve its own upload. | Not bugs: the conditions progress depends on | L2, TLC on `ChunksLiveness.cfg` | Written into the liveness model and `INV-CHK-008` |
| M-1 | The first model compared row snapshots instead of a version counter and found an ABA counterexample the real code cannot have (`range_version` only increases). | Modelling error | L2 | Model corrected; kept in `specs/README.md` as a lesson |

**Defects in the evaluation tooling itself**, found while reviewing and running it
for this log (none affects product code; all fixed on this branch):

| What | Effect | Fix |
|---|---|---|
| `sdk/python/tests/conftest.py` made the name `tests` resolve to the SDK test package in a full `pytest` run | 7 root test files failed to collect; CI's `python` job would have been red. Single-file runs passed, which hid it | `51e54e6` |
| The ledger checker only warned when no model config checks a property, and counted counterexample configs and other specs' configs | contradicted PHILOSOPHY.md section 3; CI does not run `--strict` | `3c263be` |
| The ledger report gave each test file a single layer | the chunk state machine counted as L5 only; Tier A L4 coverage showed 13% instead of 53% | `67920f4` |
| CI's TLC job listed the Chunks configs by name | Stage 2's new spec would not have been model-checked on push | `607c6dd` |
| Fixed time limits on the fast-check properties; 60-minute nightly property job | the nightly deep run would fail on time, not on a property | `e480960`, `0fa3f4f` |
| Stryker's initial test run timed out under load | no frontend mutation score | `4b8d291`, `5279e7b` |
| `test_register_records_names` left a fake crashpoint in the global registry | the "every crashpoint is exercised" check failed in a full run (order-dependent) | `4168578` |
| `specs/README.md` said TLC ran on an 8-core laptop | wrong environment in the record (it is 2 cores, 4 threads) | `7fb9a66` |

### Honest limits of this run

- **TLC proves the design for small models only**: a 2-byte file, 2 chunk
  requests, 2 finalize calls, 1 crash, under the stated assumptions (leases outlive
  writes, a write eventually succeeds). A Size 3 run before the F-2 fix stopped at
  the F-2 counterexample; the fixed design has not been checked at Size 3.
- **The model stops at job creation.** Telegram delivery, the sequential receipt
  mode, receipt expiry and the client schedulers are not modelled; tests cover them.
- **The Hypothesis state machine respects the lease assumption** (no lease expires
  mid-write), so it cannot find F-1-style races by itself; F-1 is pinned by a
  dedicated test instead. It runs on SQLite, where writes are serialized; true
  concurrent writers are only exercised by the PostgreSQL-only tests (4 tests,
  skipped locally, run in CI).
- **Crash tests simulate a crash by raising at a crashpoint** in one process, then
  "restarting" by continuing with fresh requests. They do not kill a real process
  mid-`fsync`, and do not cover torn writes inside one `write` call.
- **`adaptive.py` has no mutmut score** (see L7): its number comes from an ad-hoc
  mutator, and mutmut cannot link its tests to it yet. `files/parts/views.py` and
  `files/parts/pipeline.py` are below the 70% bar.
- **Ledger layer percentages count tagged tests only.** The roughly 600 older
  example tests are not tagged with rule IDs, so L3 coverage is understated. Seed
  rules outside uploads (access, sharing, deletion, compatibility) have one
  tagged test each and planned models and monitors (`BACKLOG.md`).
- **Monitors are tested, not deployed.** No production data has been checked yet,
  so there are no "observed" results and no escapes to report.
- **Timings are from a 2-core laptop shared with other work** and vary by run.

### Final verification at `4168578` (2026-12-20)

`tools/run_tlc.py --skip-nightly` (the CI set): all 4 configs as expected
(`Chunks.cfg` and `ChunksLiveness.cfg` pass with the same state counts as above;
`ChunksF1.cfg` and `ChunksF2.cfg` show the expected violation with traces of 8 and
19 states). Ledger check OK; `manage.py check` and `makemigrations --check` clean;
the full suites as in the table above. Still pending for the first nightly run:
mutmut on `files/parallel_chunks.py` and `adaptive.py`, and the chunk state
machine at the `nightly` Hypothesis profile.

---

## Run 2: Stage 2 (big files split into parts)

| | |
|---|---|
| Date | 2026-12-22 |
| Branch | `fix/eval-gaps`, on top of the merge of Stage 2 and Stage E (`79e9c89`) |
| Machine | the same laptop as Run 1, shared with other jobs; TLC with 2 workers and a 3 GB heap |

After the merge the ledger checker reported 10 errors and 9 warnings, one Stage 1 test
failed because it knew nothing of Stage 2's crashpoints, and most of the Stage 2 models
had never run to completion. This run fixes that.

### L1: the ledger

```
ID           Tier Status   Design   Tests  Monitor                              Layers
--------------------------------------------------------------------------------------
INV-PRT-001  A    active   1            5  ready_files_have_all_parts           L2,L3,L4,L5,L9
INV-PRT-002  A    active   2            6  part_ranges_tile_file                L2,L4,L5,L9
INV-PRT-003  A    active   1            5  stored_parts_have_hash_and_location  L2,L3,L4,L5,L9
INV-PRT-004  A    active   1            7  orphan_part_messages                 L2,L3,L4,L5,L9
INV-PRT-005  A    active   1            3  part_ranges_tile_file                L2,L4,L5,L9
INV-PRT-006  A    active   1            7  uploads_within_window                L2,L3,L4,L9
INV-PRT-007  A    active   1            5  stale_part_staging                   L2,L3,L4,L5,L9
INV-PRT-008  A    active   1            3  single_part_mirrors_file             L2,L3,L4,L9
INV-PRT-009  A    active   1            4  stalled_split_uploads                L2,L3,L4,L5,L9

31 rules (31 active, 0 planned, 0 retired); 105 tagged tests

Layer coverage of active rules (% of rules with at least one check in that layer):
  Tier  Rules     L2     L3     L4     L5     L6     L9
  A        24    71%    46%    71%    83%     8%    83%
  B         7    29%    57%    71%    29%     0%    14%
  C         0      -      -      -      -      -      -

OK
```

INV-UPL-003 stays `planned` on purpose: Stage 2's model covers split uploads
(INV-PRT-001), not the single-message job path that rule describes.

### L2: TLC on the final `Parts.tla`

| Config | Model | Result | Generated | Distinct | Depth | Time |
|---|---|---|---:|---:|---:|---:|
| `PartRanges.cfg` | sizes 1..12, part sizes 1..5, every range (constant-level) | pass | 2 | 1 | 1 | 16 s |
| `Parts_Chunks.cfg` | 3 parts x 2 chunks in any order, W=1, one corrupt chunk, no faults; unreduced | pass | 13,424 | 5,431 | 38 | 21 s |
| `Parts_Small.cfg` | 2 parts, W=1, crash + failure, hostile leases; reduced; ablation baseline | pass | 130,055 | 21,952 | 36 | 71 s |
| `Parts_SmallFull.cfg` | the same, **unreduced** (nightly) | pass | 5,295,096 | 950,338 | 47 | 413 s |
| `Parts_NoLeaseCheck.cfg` | `Parts_Small` with the lease check in `CommitPart` removed; must pass | pass | 34,212 | 6,381 | 34 | 44 s |
| `Parts_W2Faults.cfg` | 2 parts, **W=2**, crash + failure, hostile leases; reduced | pass | 852,455 | 123,885 | 38 | 307 s |
| `Parts_CorruptDedup.cfg` | 2 parts, W=1, crash + failure, corrupt chunk, dedup-linked file, hostile leases; reduced | pass | 632,043 | 99,764 | 45 | 170 s |
| `Parts_W1.cfg` | 3 parts, W=1, crash + failure, hostile leases; reduced (nightly) | pass | 656,340 | 99,604 | 47 | 154 s |
| `Parts_W2.cfg` | 3 parts, **W=2**, crash, no failure, hostile leases; reduced (nightly) | pass | 1,821,362 | 281,194 | 47 | 316 s |
| `Parts_W2All.cfg` | 3 parts, **W=2, crash + failure**, hostile leases; reduced (nightly) | pass | 5,073,555 | 682,274 | 47 | 910 s |
| `Parts_Live.cfg` | liveness: 2 parts, W=1, crash + failure, corrupt chunk | pass | 1,980 | 635 | 19 | 18 s |
| `Parts_LiveW2.cfg` | liveness: 3 parts, W=2, crash + failure, corrupt chunk | pass | 80,601 | 19,042 | 26 | 123 s |

**All of them ran to completion with no error**, among them everything the 2026-12-20 runs
left open: W=2, dedup with a corrupt chunk, liveness, and the combination of 3 parts, W=2,
a crash and a Telegram failure, which had no config before. No bound was tightened. The
models became tractable through a state reduction (stale values removed, plus the
`SafetyView` argued in `Parts.tla`). Evidence that it hides nothing:

- `Parts_SmallFull.cfg` has 950,338 states. Printing the view of each gives 21,952
  distinct views: exactly the number of states `Parts_Small.cfg` explores.
- The same comparison for 2 parts, W = 2, a corrupt chunk, dedup, one crash, no failure
  and 2 messages: 1,429,417 unreduced states, 68,610 distinct views, and 68,610 states in
  the reduced run. (Printing the views, and this second model, were one-off runs.)

Counterexamples: every guard the design relies on can be removed, and TLC then finds the
bug with the reduction in place. These configs run on every push.

| Config | Guard removed | Property that fails | Trace (states) |
|---|---|---|---:|
| `Parts_Bug_AdoptQueued.cfg` | recovery adopts a message queued for deletion | `NoReferencedMessageDeleted` | 12 |
| `Parts_Bug_TrustQueue.cfg` | the deleter skips its reference re-check | `NoReferencedMessageDeleted` | 12 |
| `Parts_Bug_EarlyDrop.cfg` | staging dropped before the part is hashed | `CrashSafeStates` | 7 |
| `Parts_Bug_NoWindow.cfg` | chunks accepted beyond the window | `WindowBound` | 3 |
| `Parts_Bug_RewriteStaged.cfg` | a wrong chunk may overwrite a staged part | `StoredPartMatchesHash` | 7 |
| `Parts_Bug_SkipFileHash.cfg` | finalize ignores the whole-file sha256 | `ReadyImpliesComplete` | 16 |
| `Parts_Bug_NoRecovery.cfg` | expired transfers are never recovered (liveness) | `UploadsComplete` | 8 |

`RewriteStaged`, `SkipFileHash` and `NoRecovery` are new; the others replace the by-hand
ablations of 2026-12-20. No new design bug was found.

### L5: crash everywhere, across stages

23 crashpoints are registered: 8 in `files/views.py`, 15 in `files/parts/pipeline.py`. A fault
test now declares the points it dies at and fails if it did not really crash there;
`tests/evaluation/test_crashpoint_coverage.py` compares the `crashpoint()` calls in the source,
the registry and those declarations. Result: 23 of 23 exercised. Removing one declaration
makes it fail, naming the point.

### L7: mutation testing

`files/parts/` (all modules but the Telegram transport) is now in mutmut's configuration, one
nightly job per group. The first four nightly runs (2026-12-23 to 2026-12-26) stopped before
testing any of the 3,970 mutants, because `conftest.py` was missing from mutmut's copy of the
project. The first real scores come from a manual run on 2026-12-26
([run 52015291304](https://github.com/mxyptlik/telestore-server/actions/runs/52015291304), commit
`35e7003`, mutmut 3.10.0, bar 70%):

| Group | Score | Killed + timed out | Survived | No tests | Job time |
|---|---|---|---|---|---|
| `stage1` (`parallel_chunks.py`, SDK `adaptive.py`) | 38.3%, **not a fair number** (see below) | 272 of 711 | 58 | 381 | 12 min |
| `parts-pipeline` | **56.7%**, below the bar | 839 of 1,479 | 602 | 38 | 79 min |
| `parts-hashing-views` | **50.5%**, below the bar | 558 of 1,104 (6 more crashed the interpreter and are not counted) | 404 | 142 | 130 min |
| `parts-other` | **70.9%**, just above the bar | 475 of 670 | 195 | 0 | 17 min |

**`stage1` is mismeasured.** All 381 mutants without tests are in `adaptive.py`, in every one of its
functions. mutmut names a mutant after its file path (`sdk.python.telestore.adaptive`), but the
tests import `telestore.adaptive`, so it finds no test for any of them. `parallel_chunks.py` alone
scores 82.4% (272 of 330). `adaptive.py` still has no mutmut score. It now has its own setup in
`sdk/python/pyproject.toml` and its own job, run from that folder, where both names are the same.

**Per file, `parts-hashing-views` splits in two.** `views.py` scores 37.0% (229 of 619) and is the
real gap. `hashing.py` scores 67.8% (329 of 485); 66 of its 104 mutants without tests are in the two
functions that load OpenSSL when the module is imported, before mutmut links calls to tests.

**Weakest functions** (survived + no tests, of all mutants): `views.receipt_request` 176 of 221,
`pipeline.recover_part` 104 of 155, `pipeline.finalize` 68 of 141, `views.complete` 65 of 99,
`pipeline.pump` 55 of 117, `views.payload` 42 of 89, `pipeline.message_references` 40 of 78,
`pipeline.cleanup_abandoned` 39 of 64, `views.discard` 38 of 38, `hashing._python_update` 38 of 38.
A survivor is a change that no selected test noticed. It is not a known bug, and some survivors only
change message texts. `tests/operations/test_part_retry.py` (24 tests of the pipeline) is not in
mutmut's test selection, so the pipeline score may be lower than the whole suite deserves.

**Tests added for these gaps (2026-12-27; no new mutmut score yet).** `test_parts_requests.py`
(receipts, refusals, cancelling, completing), `test_parts_recovery.py` (every pipeline action on its
own) and `test_parts_hashing.py` (both SHA-256 paths against hashlib). The last one was named in
`hashing.py` but had never been written. They found no defect in the application. Those three files and
`test_part_retry.py` are now in mutmut's selection. A local in-process sample (AST mutations, changed
strings and `keyword=None`; **not mutmut**, and only indicative) caught 79 of 80 mutants in `views.py`
with `test_parts_requests.py` alone, and 30 of 35 in `pipeline.py` with the recovery, flow and
counterexample tests. As a control, the unchanged functions, recompiled the same way, passed. The
missed one in `views.py` now has a check. Of the five in `pipeline.py`, two rename a crashpoint, two
return None instead of a false value, and one turns a retry delay of 0 seconds into 1.

### L9: production monitors

One registry for all stages: 16 monitors (8 in `core/invariant_monitors.py`, 8 in
`files/invariant_monitors.py`), one runner, one alert per failing monitor
(`invariant_violation.<name>`). Celery beat runs them all every 15 minutes
(`check-invariants`); before, only the Stage 2 ones were scheduled. Not deployed yet, so
still nothing *observed*.

### Findings

| ID | What | Severity | Found by | Status |
|---|---|---|---|---|
| **F-4** | A split upload stays `finalizing`, without a job, while its parts are sent to Telegram. The Stage 1 monitor `finalizing_receipts_not_stuck` read that as a crashed finalize after 30 minutes and would have raised a false critical alert on a healthy big upload once scheduled. | Medium (operations): false alarms; no data at risk | reviewing both stages' monitors as one set; test fails before the fix | **Fixed**: split receipts are left to `stalled_split_uploads` (6 h) |
| **F-5** | The Python SDK kept the receipt of the parallel chunk response it *processed* last. If the older of two responses came last, a split upload failed with "stopped before every byte was sent" although the server had every byte. The browser re-reads the receipt, so it is not affected. This entry first said single-message uploads recover by resuming; that was wrong, see F-6. | Medium: a finished big upload reported as failed (a retry with the same key would find it); no data lost | an existing SDK test failed once under heavy machine load; then reproduced with a forced order | **Fixed** in `bc1f30d` with a deterministic test |
| **F-6** | The same out-of-order replies also broke single-message parallel uploads in the Python SDK: it sent a chunk again and stopped with "Unexpected offset after an acknowledged chunk" although the server had every byte. The F-5 fix covered split uploads only. | Medium: a finished upload reported as failed; no data lost. Unreleased code: SDK 0.2.3 sends one chunk at a time | the first GitHub run of the pull request had an SDK test failure that passed on the next run of the same commit; its log was not read, but repeating the suite locally failed 1 run in 4 with this error | **Fixed**: the SDK reads a fresh receipt whenever the last reply looks incomplete; `test_replies_read_out_of_order_do_not_fail_a_finished_upload` fails without the fix |

### Honest limits of this run

- Model sizes: at most 3 parts, 2 workers, W=2, one crash, one failure. 3 parts are not
  combined with dedup or a corrupt chunk; liveness assumes a live worker keeps its lease.
- The view comparison was run for two small configs, not for the largest ones; there the
  reduction rests on the written argument.
- The changed nightly workflow has not run on GitHub; its YAML was only parsed.

### Live Telegram drill for split files (2026-12-23)

`tools/live_transfer/split_drill.py`, run once from the owner's laptop with a real Telegram user
session, a new private channel (deleted afterwards) and a new SQLite database. All 9 checks passed:
the SDK stored 24,117,255 random bytes as 3 messages; the full download and ranges across both part
boundaries were byte-identical; a lost reply, a send that never happened and a double send were each
recovered with exactly one message per part; trash and restore worked; a permanent delete removed only
that file's messages; every production monitor was clean.

Limits: 11 MiB and 64 KiB parts, not 1 GiB; the lost outcomes were injected around the real transport,
no worker process was killed; the worker tasks were called directly, without Celery, PostgreSQL or a web
server; no FloodWait occurred. The upload took 309 s and the download 269 s.

**Why it was slow, and two more runs the same night.** Telethon had no fast AES: `cryptg` was not in
`requirements.txt`, and on Windows it found no usable OpenSSL, so it encrypted in pure Python. The
drill was repeated twice on one faster network, once with and once without `cryptg` (one run each; all
9 checks passed both times):

| 24 MB file | First network, no cryptg | Second network, no cryptg | Second network, cryptg |
|---|---|---|---|
| Upload | 309 s | 136 s (114 s of processor time) | 49 s (4 s) |
| Download | 269 s | 218 s (140 s) | 24 s (1 s) |
| All checks | 776 s | 435 s | 130 s |

`cryptg` is now required and `tests/core/test_telegram_encryption.py` fails without it. On Linux
Telethon can use OpenSSL instead; the hosted image was not measured. These are laptop numbers, not a
speed result for a hosted server.

## Faster files, step 1: download login (2026-12-23)

- Backend and SDK: 851 passed, 15 skipped, 0 failed (Windows, SQLite, `download_login` off except in its own tests).
- `specs/session/DownloadLogin.tla`: 5 configs, all as expected (two pass, three deliberately broken designs are caught).
- 5 hand-made code faults (no recheck before a quiet close, no file lock, connection never returned, missing login ignored, blocking queue on the shared loop): all caught by `tests/core/test_download_login.py`.
- Found while building: a new login could not find a channel whose stored id lacks the `-100` prefix, so its first download would have failed. Fixed, with a test.
- Not tested: real Telegram, Linux, PostgreSQL, and any speed gain.
- `tools/live_transfer/download_login_drill.py` compares downloads with the login off and on. Its rehearsal (fake Telegram)
  found that the first version waited in 20 ms steps when the reader was slow, which capped speed. Fixed, with a test. The live run is pending.
