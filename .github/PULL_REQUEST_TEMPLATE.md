## Problem and change

Link the issue; describe the observable behavior before and after the change.

## Verification

- [ ] Focused regression tests added or updated for changed behavior.
- [ ] Applicable backend, PostgreSQL and frontend checks pass.
- [ ] API compatibility, access control and transfer/retry behavior reviewed where affected.
- [ ] Migrations, deployment impact and rollback documented where required.
- [ ] Updated relevant documentation and UI screenshots where applicable.
- [ ] No credentials, sessions, customer data or private links included.

Describe manual or integration tests, including whether Telegram was simulated or live.

## Evaluation (docs/evaluation/PHILOSOPHY.md, layer L8)

Risk tier of this change: A (data and access) / B (behaviour) / C (presentation)

- [ ] Rules this change touches are in `docs/evaluation/ledger/` (new rules added, none deleted) and `tools/check_invariant_ledger.py` passes.
- [ ] Tier A: the TLA+ model is updated and `tools/run_tlc.py` is clean; new counterexamples are recorded in `specs/README.md`.
- [ ] Every new rule has a tagged property/stateful test and, for Tier A, a fault test reaching each new crashpoint.
- [ ] SDK transcript replays pass unchanged (transcripts are never re-recorded to make a replay pass).
- [ ] Tier A: mutation score of the changed modules is at or above the bar, or the shortfall is explained.
- [ ] Tier A: a production monitor exists for every new rule, or a `planned:` entry is in `docs/evaluation/BACKLOG.md`.
- [ ] Findings and numbers are recorded in `docs/evaluation/RESULTS.md`.
