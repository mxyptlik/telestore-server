# Invariant Ledger

The ledger lists every rule TeleStore promises. The rules and their checks are explained in the [Evaluation Philosophy](../PHILOSOPHY.md).

## Layout

The ledger is split into one YAML file per area. Different features can then add rules at the same time without editing the same file:

```
docs/evaluation/ledger/
  seed.yaml      rules already true before Stage E
  chunks.yaml    Stage 1: parallel resumable chunks
  parts.yaml     Stage 2: big files split into parts
  ...
```

## Entry format

```yaml
- id: INV-PRT-001             # unique; INV-<AREA>-<NNN>
  rule: >-
    A file is ready only if all parts are stored, sizes sum to the file size,
    and the whole-file sha256 matches.
  area: uploads               # uploads | parts | deletion | access | sharing | compat | observability | operations
  tier: A                     # A data/access, B behaviour, C presentation
  design:                     # TLA+ properties, as "<spec path>#<property name>"
    - specs/upload/Parts.tla#ReadyImpliesComplete
  monitor: ready_files_have_all_parts   # production reconciler check name, or null
  added: "2026-12"            # stage or date
  status: active              # active | planned | retired
  escapes: []                 # links or notes for production bugs that broke this rule
  note: >-                    # optional: assumptions, narrowed wording, known limits
    ...
```

A check that does not exist yet is written `planned:<file>`, for example
`design: [planned:docs/evaluation/BACKLOG.md]` or
`monitor: planned:docs/evaluation/BACKLOG.md`. The named file must exist and
mention the rule ID, so every gap has a written plan.

You don't list tests in the ledger. Tests declare which rule they check, and the ledger checker finds them by searching for these tags:

- **pytest:** `@pytest.mark.invariant("INV-PRT-001")`. A test may carry several marks.
- **vitest:** put `[INV-PRT-001]` in the test or describe name.

## Rules enforced by the ledger checker

`tools/check_invariant_ledger.py` runs in CI and fails when:

- an ID is duplicated or malformed;
- an `active` tier A rule has no `design` property, no tagged test, or no `monitor` (`planned` monitors must be listed in the stage plan);
- a test is tagged with an ID that is not in the ledger;
- a `design` entry names a spec file or property that does not exist, or a
  property that no passing model checks (a `<Spec>*.cfg` next to the spec with
  `\* EXPECT: pass` that lists it under `INVARIANT` or `PROPERTY`; configs kept
  to reproduce a counterexample do not count);
- a `planned:<file>` entry names a file that is missing or does not mention the rule ID.

It warns (and fails only with `--strict`) when:

- a rule's area is not one of the documented areas;
- a `monitor` name is not registered with `@monitor("<name>", ...)` in an `invariant_monitors.py`.

### Layers in the report

`--json` and the human report show, per rule, which layers check it. Layers are
inferred, so follow these conventions (a test file counts for every layer whose
tools it imports; L3 only if it imports none of them):

| Layer | Counted when |
|---|---|
| L2 | the rule has at least one existing `design` property |
| L3 | a tagged test file uses none of the tools below |
| L4 | a tagged Python test file imports `hypothesis`, or a vitest file imports `fast-check` |
| L5 | a tagged test file imports `core.crashpoints`, `tests.support.faults` or `tests.support.fake_telegram` |
| L6 | a tagged test file imports `tests.support.sdk_transcripts` |
| L9 | the rule's monitor is registered in an `invariant_monitors.py` (tests importing the monitors also count) |

Run it locally with `python tools/check_invariant_ledger.py` (add `--json` for metrics).
