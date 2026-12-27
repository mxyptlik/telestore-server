# Evaluation: how to use it

This is the working manual for [PHILOSOPHY.md](PHILOSOPHY.md). It says which file
does what, how to run each layer, and what to do when you add a feature. The
evidence log (what was run and what it found) is [RESULTS.md](RESULTS.md).

## Map

| Layer | What | Where |
|---|---|---|
| L1 Rules | The Invariant Ledger | `docs/evaluation/ledger/*.yaml` (format: `ledger/README.md`) |
| L1 enforcement | Ledger checker (CI job `invariant-ledger`) | `tools/check_invariant_ledger.py` |
| L2 Design | TLA+ models and TLC runner (CI job `tlc`) | `specs/<area>/*.tla`, `*.cfg`, `specs/README.md`, `tools/run_tlc.py` |
| L3 Examples | Ordinary tests | `tests/<app>/`, `sdk/python/tests/`, `frontend/tests/` |
| L4 Properties | Hypothesis state machine and properties; fast-check | `tests/files/test_eval_chunk_machine.py`, `tests/files/test_parts_state_machine.py`, `sdk/python/tests/test_eval_adaptive_properties.py`, `frontend/tests/evaluation/` |
| L5 Faults | Crashpoints, crash-everywhere helper, fake Telegram, cross-stage coverage | `core/crashpoints.py`, `tests/support/faults.py`, `tests/support/fake_telegram.py`, `tests/files/test_eval_chunk_faults.py`, `tests/files/test_parts_crashpoints.py`, `tests/evaluation/test_crashpoint_coverage.py` |
| L6 Compatibility | Recorded SDK transcripts, replayed every run | `tests/support/sdk_transcripts.py`, `tests/support/transcripts/`, `tests/evaluation/test_sdk_transcripts.py` |
| L7 Test the tests | Mutation testing (nightly; upload controllers and chunk protocol also on pull requests) | `setup.cfg` (mutmut), `frontend/stryker.config.json`, `tools/mutation_score.py`, `tools/ast_mutation_sample.py` (local stand-in) |
| L9 Production | Invariant monitors, command and schedule | `core/invariant_monitors.py` (registry), `<app>/invariant_monitors.py`, `python manage.py check_invariants`, Celery beat `check-invariants` (every `INVARIANT_MONITOR_INTERVAL_SECONDS`, default 900) |
| Backlog | Planned models and monitors | `docs/evaluation/BACKLOG.md` |

CI: `.github/workflows/checks.yml` runs the ledger check, the fast TLC models and
every test (including L4 at the `ci` profile and L6 replays) on each push.
`.github/workflows/evaluation-nightly.yml` runs deep property runs, every TLC
model and mutation testing nightly or on demand.

## Running each layer locally

```sh
# setup (once)
python -m pip install -r requirements.txt -r requirements-dev.txt -e './sdk/python[dev]'
(cd frontend && npm ci)

# L1: ledger consistency and coverage table
python tools/check_invariant_ledger.py            # --json for machine output, --strict to fail on warnings

# L2: model checking (Java 11+ and tla2tools.jar v1.7.4; see specs/README.md)
python tools/run_tlc.py                           # every model, compared with its EXPECT line
python tools/run_tlc.py --only Chunks.cfg
python tools/run_tlc.py --skip-nightly            # the CI set (skips "\* RUN: nightly" configs)
python tools/run_tlc.py --workers 2 --heap 3g --timeout 3600 --only Parts_W2All.cfg   # small machine; a timeout is INCOMPLETE, not a pass

# L3-L6: everything is part of the normal suites
python -m pytest -q
(cd frontend && npm test)

# only the tests for one rule
python -m pytest -q -m invariant -k CHK           # or grep the ID: grep -rn INV-CHK-003 tests

# L4 deeper runs
HYPOTHESIS_PROFILE=nightly python -m pytest tests/files/test_eval_chunk_machine.py
(cd frontend && VITE_FAST_CHECK_RUNS=2000 npx vitest run tests/evaluation)

# L7 mutation testing
python -m pip install -r requirements-mutation.txt    # second step, separate environment: replaces the pinned click
mutmut run && python tools/mutation_score.py --mutmut --min 70    # Linux/macOS/WSL
(cd sdk/python && mutmut run && python ../../tools/mutation_score.py --mutmut --min 70)   # the SDK's controller
(cd frontend && npx stryker run)                                  # any OS
python tools/ast_mutation_sample.py files/parts/layout.py --tests tests/files/test_parts_reads.py   # Windows; not a mutmut score

# L9 production monitors (read-only; records deduplicated OperationalAlerts)
python manage.py check_invariants --list
python manage.py check_invariants --no-alerts      # report only
python manage.py check_invariants --json           # for dashboards
python manage.py check_part_invariants             # only the Stage 2 rules; alerts only with --alert
```

Hypothesis profiles (`tests/support/hypothesis_profiles.py`): `ci` (default,
derandomized so a red build reproduces; 60 examples of up to 25 steps), `nightly`
(fresh seeds, 2,000 examples of up to 60 steps), `dev` (10 examples). The SDK
property tests run without Django and register their own, larger profiles in
`sdk/python/tests/test_eval_adaptive_properties.py` (200 / 5,000 / 20 examples).
fast-check runs use a fixed seed; `VITE_FAST_CHECK_RUNS` raises the count.

Mutation testing: `setup.cfg` lists the mutmut targets and the tests that cover
them. Stryker runs vitest through `frontend/vitest.stryker.config.js`, which only
raises the test timeout and selects the suites that exercise the controller.
mutmut 3 needs `fork`, so on Windows run it in WSL; reports go to `mutants/` and
`frontend/reports/mutation/` (both ignored by git).

## Adding a feature (the loop in practice)

1. **Rules.** Add rows to `docs/evaluation/ledger/<area>.yaml`: ID, tier, plain
   statement, and `design` / `monitor` entries (`planned:docs/evaluation/BACKLOG.md`
   until they exist). Run the checker: it fails until every Tier A rule has a test.
2. **Design (Tier A).** Write `specs/<area>/<Model>.tla` and a `<Model>.cfg` with
   `\* EXPECT: pass`. Name the properties the ledger refers to (`<spec>#<Property>`).
   Keep a small config fast enough for CI; mark larger ones with a `\* RUN: nightly`
   line so only the nightly workflow runs them (CI picks up new specs by itself).
   When TLC finds a counterexample, keep its config with `\* EXPECT: violation <P>`
   until the design is fixed, then keep it as a regression of the old design.
   Give every guard the design relies on an ablation: a `Bug` constant that removes
   it and a config that must fail (see `Parts_Bug_*.cfg`). They run in seconds and
   show after every spec change that the model can still catch the bug. If the
   model is too big, reduce the state with a `VIEW` whose soundness is argued in the
   spec, and compare it with an unreduced run (`specs/upload/README.md`).
3. **Crashpoints.** Mark each step that changes durable state:
   `crashpoint('area_step_before_commit')`, and `register(...)` the names at import
   time. `tests/support/faults.crash_everywhere` can then crash at each one. Mark
   the fault test `@exercises_crashpoints(...)`; it fails if it did not really
   crash there, and `tests/evaluation/test_crashpoint_coverage.py` fails while any
   crashpoint of any stage has no such test.
4. **Tests.** Tag tests with `@pytest.mark.invariant('INV-...')` (Python) or put
   `[INV-...]` in the vitest `describe`/`it` name. Prefer a state machine whose
   rules use the TLA+ action names; check invariants after every step.
5. **Fakes.** Use `tests.support.fake_telegram.FakeTelegram` for anything that
   talks to Telegram, and script faults with `telegram.script(Fail(), FloodWait(30), ...)`.
6. **Compatibility.** When an SDK is released, record its transcript (see the
   docstring of `tests/evaluation/test_sdk_transcripts.py`) and commit it. Never
   edit a transcript to make a replay pass: it is evidence of what old clients do.
7. **Monitors.** Add `@monitor('<name>', 'INV-...')` functions to
   `core/invariant_monitors.py` or your app's own `invariant_monitors.py`
   (read-only queries that return offending ids), and test each one against a
   seeded violation. Beat, the command and alerts pick them up by themselves.
   Check that older monitors stay quiet on the new feature's normal states.
8. **Mutation.** Add the new Tier A module to `setup.cfg` / `stryker.config.json`.
9. **Record the evidence** in `RESULTS.md`: TLC stats, findings, scores.

## When a check fails

- **Ledger checker:** the message names the file and rule. Unknown test tags,
  missing properties and properties no passing `<Spec>*.cfg` checks are errors;
  `--strict` also fails warnings (unknown area, unregistered monitor name).
- **TLC violation:** `run_tlc.py` prints the end of the trace. Read it as a story of
  steps; reproduce it as a regression test before changing code or model.
- **Hypothesis:** the failure prints the shrunk step list (and a reproduction
  blob in the nightly profile). Turn it into an ordinary regression test.
- **Transcript replay:** a status or field change breaks released SDKs. Restore
  the old behaviour, or version the endpoint; do not re-record.
- **Monitor alert:** `check_invariants --only <name> --no-alerts --json` lists
  sample ids. Investigate before changing data; monitors never repair.
