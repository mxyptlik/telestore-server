# Implementation and design records

These documents record TeleStore's product decisions, frontend work and remaining engineering tasks. Contributors should start with the [main README](../../../README.md) and [contribution guide](../../../CONTRIBUTING.md).

## Continue implementation

- [Build status](BUILD-STATUS.md): implemented behavior, validation and deployment limits.
- [TODO](TODO.md): completed and outstanding work.
- [Agent continuation protocol](AGENT-START-HERE.md): how to implement missing backend support before connecting UI controls.
- [Repository layout](../../development/REPOSITORY_LAYOUT.md): current paths and test commands.

## Design and architecture context

- [Product understanding](01-PRODUCT-UNDERSTANDING.md), [source gaps](02-EVIDENCE-AND-GAPS.md), [revamp plan](03-REVAMP-PLAN.md).
- [Monitoring/control plan](04-OBSERVABILITY-CONTROL.md), [API requirements](05-API-CONTRACTS.md), [technical guide](06-TECHNICAL-GUIDE.md).
- [Implementation backlog](07-IMPLEMENTATION-BACKLOG.md), [visual system](08-DESIGN-SYSTEM.md), [campaign direction](09-CAMPAIGN.md), [owner analytics](10-OWNER-ADMIN-ANALYTICS.md).

Plans describe intent and can include work that is not shipped. Current source, migrations, tests and the latest dated build-status entries take precedence. Do not introduce a second frontend or treat a design fixture as a working backend feature.

## Historical QA evidence

The [functionality report](evidence/functional-qa/REPORT.md), [developer-page checks](evidence/developers/README.md) and other evidence subdirectories are dated snapshots from isolated generated data. Counts and localhost links in those records describe their original test runs; they are not a public demo or current availability claim.

Use the [current self-hosting guide](../../guides/SELF_HOSTING.md) for real deployment and the [frontend README](../../../frontend/README.md) for the local preview.
