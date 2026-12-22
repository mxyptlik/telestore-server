# The TeleStore Evaluation Philosophy

> **Prove the rules, test the code, watch production, and turn every surprise into a new rule.**

Status: v0.1 draft, 2026-12-19. It is a living document: every feature adds to it.
It is written so it can later become a public white paper.

---

## 1. Why this exists

TeleStore holds other people's files. For a storage product, the bugs that matter are the rare ones:

- an upload marked "done" with a missing piece
- a delete that removes bytes another file still needs
- a crash at exactly the wrong moment

Ordinary tests check the cases someone thought of. These bugs live in the cases nobody thought of: odd orderings of events, retries, crashes and concurrent users.

This philosophy is how TeleStore looks for those cases on purpose, for every feature, for the life of the product.

## 2. Principles

1. **Rules come before code.** Every feature starts by writing down what must always be true (its *invariants*), in plain words, with an ID.
2. **One rule, many checks.** Each rule is checked at several layers: design, code, crashes, compatibility and production. Each layer catches what the others miss.
3. **Check the design before the code.** For anything involving state, concurrency or data lifecycle, the design is model-checked (TLA+) before implementation starts. Fixing a design bug on paper is cheap; fixing it in production data is not.
4. **Explore, don't just list.** Prefer tools that generate cases (model checkers, property-based tests) over tests that only replay hand-picked examples.
5. **Assume crashes and hostile timing.** Every step that changes data must be safe if the process dies right before or right after it.
6. **Old clients are a contract.** Released SDKs and stored data formats keep working. Compatibility is tested, not hoped for.
7. **Unknown is not zero.** A metric or health check that wasn't collected reports "not collected", never a fake healthy value. (The owner console already follows this rule.)
8. **Production keeps checking.** The same rules run against real data continuously. A violation becomes an incident.
9. **Every escape grows the ledger.** Any bug that reaches users becomes a new rule plus the checks that would have caught it. The ledger only grows.
10. **Be honest about limits.** We say exactly what was proven, what was tested and what was only observed. We never claim "bug-free".

## 3. The Invariant Ledger, the heart of the system

The ledger, `docs/evaluation/ledger/` (one machine-readable YAML file per area, documented in its `README.md`), lists every rule TeleStore promises. Each row says:

| Field | Example |
|---|---|
| ID | `INV-UPL-003` |
| Rule (plain words) | A file is only `ready` when every part is stored and its checksum matches. |
| Area / risk tier | Uploads / **A** |
| Design check | TLA+ property `ReadyImpliesComplete` in `specs/upload/Upload.tla` |
| Code checks | `@pytest.mark.invariant("INV-UPL-003")` on property, stateful and fault tests |
| Compatibility | n/a |
| Production monitor | Reconciler check `ready_files_have_all_parts` → incident `invariant_violation` |
| Added | Stage 2, 2026-12 |
| Escapes | none yet |

**"Add to the rows, do it over and over":**

- Every new feature adds rows.
- Every bug that escapes adds rows.
- Rows are never deleted, only marked retired along with the feature they belonged to.

**The ledger is enforced by CI.** A script (`tools/check_invariant_ledger.py`) fails the build when:

- a Tier A rule has no tagged test, or has neither a TLA+ property nor a `planned:` backlog entry, or neither a production monitor nor a `planned:` entry
- a test is tagged with an ID that isn't in the ledger
- a TLA+ property named in the ledger doesn't exist in the spec, or no model configuration checks it

This keeps the philosophy from becoming a document nobody follows.

### Seed rules (already true today, to be written down first)

The one-line wording below is the intent. Where the code guarantees something narrower, the ledger (`docs/evaluation/ledger/seed.yaml`) states what is actually guaranteed and says why in a note.

| ID | Rule |
|---|---|
| INV-UPL-001 | A completed upload's stored bytes equal the bytes the client sent (sha256 match). |
| INV-UPL-002 | Retrying any upload request never creates a second file (idempotency). |
| INV-UPL-003 | A file is `ready` only if all its stored pieces exist and are verified. |
| INV-UPL-004 | A crash at any point leaves an upload either resumable, retryable or cleanly failed; never `ready` with missing data. |
| INV-DEL-001 | A Telegram message is never deleted while any live, trashed or recoverable file references it. |
| INV-DEL-002 | A trashed file is restorable until its retention window ends (60 days). |
| INV-ACC-001 | A user can never read, list, share or delete another user's file. |
| INV-SHR-001 | An expired or revoked share link serves nothing. |
| INV-CMP-001 | Requests made by released SDKs (0.2.2, 0.2.3) still succeed with the same meaning. |
| INV-OBS-001 | An uncollected metric is reported as `not_collected`, never as zero or healthy. |
| INV-OPS-001 | Every owner write action produces an audit record before it takes effect. |

## 4. Risk tiers: how much checking a change needs

| Tier | What | Required layers |
|---|---|---|
| **A: Data and access** | Uploads, storage, deletion, dedup, backup/recovery, auth, sharing, migrations of stored data | All layers (L1–L9) |
| **B: Behaviour** | Upload UX logic, quotas, rate limits, admin controls, SDK behaviour | L1, L3–L6, L8, L9 |
| **C: Presentation** | Layout, copy, styling | L3, L8 |

When in doubt, use the higher tier.

## 5. The layers

| # | Layer | Question it answers | Tools |
|---|---|---|---|
| L1 | **Rules** | What must always be true? | Invariant Ledger |
| L2 | **Design model check** | Is the *design* right under every ordering, crash and retry? | TLA+ with the TLC model checker (Apalache optional) |
| L3 | **Example tests** | Do the cases we know about work? | pytest, vitest + Testing Library (today: 520 / 100 / 86 tests) |
| L4 | **Property and stateful tests** | Does the *code* keep the rules under thousands of generated sequences? | Hypothesis (`RuleBasedStateMachine`), fast-check (model-based) |
| L5 | **Fault injection** | Does it recover from crashes, timeouts, FloodWait, full disks? | Named crashpoints + a fake Telegram provider |
| L6 | **Compatibility contracts** | Do old clients and old data still work? | Recorded SDK request transcripts replayed in CI; migration forward/back tests |
| L7 | **Test-the-tests** | Would our tests notice if the code were wrong? | Mutation testing: mutmut (Python), Stryker (TS), on Tier A modules |
| L8 | **Review** | Does the change match the ledger and the design? | Ledger-aware review checklist; AI review + owner review |
| L9 | **Safe rollout + production monitors** | Is it still true with real users and real Telegram? | Feature flags, reversible migrations, owner-first canary, live drills, reconciler monitors |

### L2, design model check, in practice

- The specs live in `specs/<area>/*.tla`, each with a small `.cfg` model: for example 3 chunks, 2 parts, 2 workers, 1 crash allowed anywhere.
- The specs model the real actions: chunk arrives, part assembled, worker claims, worker crashes, Telegram fails or FloodWaits, user deletes or restores, retry fires.
- TLC explores every interleaving and checks the ledger properties, both safety ("never X") and liveness ("eventually Y, if Telegram recovers").
- A counterexample is a gift: it becomes a design fix *and* a new regression test.
- CI runs TLC on every change to `specs/` and to Tier A code.
- **Honest limit:** this proves the *design*, for the modelled size, under the stated assumptions. It does not prove the Python code. L4 closes that gap.

### L4, linking the model to the code

- The Hypothesis state machine uses **the same action names and the same rules** as the TLA+ spec.
- It drives the real Django services against a fake Telegram and checks every ledger rule after every step.
- When the code and the spec disagree, one of them is wrong, and we find out which.
- Shrinking turns a failing 400-step run into the 5 steps that matter.

### L5, crashpoints

- Tier A code marks dangerous moments with `crashpoint("part_uploaded_before_commit")`. In production these do nothing.
- Fault tests enumerate every crashpoint: crash there, restart the workers, run recovery, then check the ledger.
- The fake Telegram provider can be scripted to time out, FloodWait, return duplicates or lose a message.

### L9, production monitors

- A scheduled reconciler checks ledger rules against real data. For example: ready files whose parts are missing, orphaned Telegram messages, staging older than its lease.
- Violations create `OperationalAlert`s, which are already delivered to Telegram.
- Live drills (`tools/live_transfer/`) run before enabling a Tier A feature for everyone.

## 6. The feature lifecycle (the loop)

Every feature goes through this loop. It is the "do it over and over again" part.

```
1. Write rules        → add rows to the ledger (with tier)
2. Model the design   → TLA+ spec, run TLC, fix the design until clean   (Tier A)
3. Build              → code + example tests
4. Generate & break   → property/stateful tests, crashpoints, compat replays
5. Test the tests     → mutation score on touched Tier A modules
6. Review             → ledger checklist: every new rule has every required check
7. Roll out           → flag off → owner account → live drill → everyone
8. Watch              → production monitors for the new rules
9. Learn              → any escape: add rule + checks, re-run 2–6
```

### Definition of done (Tier A)

- [ ] Ledger rows added, with plain-language rules
- [ ] TLA+ spec updated; TLC clean on the agreed model sizes; run stats recorded (states explored, depth)
- [ ] Every new rule has ≥1 tagged property/stateful test and ≥1 fault test
- [ ] Compatibility replays for SDK 0.2.2/0.2.3 (and any newer release) pass
- [ ] Mutation score on changed Tier A modules ≥ the agreed bar (start at 70%, raise over time)
- [ ] Migration tested forward and backward on a copy of realistic data
- [ ] Behind a feature flag; rollout steps written
- [ ] Production monitor deployed for every new rule
- [ ] Full suites green: backend, SDK, frontend, type-check, lint, build, ledger check

## 7. What we measure about our own checking

These numbers are tracked per release, and they make good white-paper material:

- Rules in the ledger, by tier, and the % with every required check
- TLC: distinct states explored per spec, and counterexamples found (design bugs caught before code)
- Property-test runs per CI and shrunk failures found
- Mutation score per Tier A module
- **Escapes:** bugs found in production that no layer caught, and how many new rules they produced
- Time from a production monitor firing to the fix

## 8. Honest limits (we publish these too)

- Model checking proves designs for bounded model sizes, under assumptions we wrote, such as "Telegram eventually answers". Reality can break assumptions.
- Tests and properties are only as good as the rules written. A missing rule is a blind spot; escapes reveal blind spots, which is why the ledger grows.
- Telegram's real behaviour (rate limits, outages, policy changes) can't be fully modelled. Live drills and production monitors cover that.
- No method makes software bug-free. This one makes the *important* bugs rare, caught early and visible fast.

## 9. Adoption plan (Stage E)

1. Create `docs/evaluation/` with the ledger and the seed rules.
2. Add dev dependencies (Hypothesis, fast-check, mutmut, Stryker) and the TLA+ tools to CI, pinned to versions with checksums.
3. Build the shared test harness: fake Telegram provider, crashpoint hook, SDK transcript recorder/replayer.
4. Write `tools/check_invariant_ledger.py` and wire it into `checks.yml`.
5. **Retrofit Stage 1:** a TLA+ spec for parallel out-of-order chunks plus finalize, a Hypothesis state machine, crashpoints on finalize. This proves the approach on real work.
6. Apply it in full to Stage 2 from day one.
