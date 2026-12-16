# Next agent: start here

Read repository [AGENTS.md](../../../AGENTS.md), [PRODUCT.md](../../../PRODUCT.md), [frontend/parity guide](../../development/FRONTEND.md), [BUILD-STATUS](BUILD-STATUS.md) and [TODO](TODO.md), then inspect the actual Git diff. `frontend/` is the only frontend. Do not recreate removed templates or static previews.

F01–F09 and web F13 are implemented to the scope recorded in BUILD-STATUS. F10–F12/F14 remain partial. Continue those concrete gaps; do not restart design or discovery. Current brand assets are in `frontend/public/brand/`; existing integration is complete.

## If the backend capability does not exist

Do the backend work as part of that slice; do not fill the production frontend with permanent mocks.

| Step | Required output |
|---|---|
| Verify | Trace current model/view/service and tests. Record existing / partial / missing in the ticket. |
| Contract | Define request/response, ownership/permission, error/empty states, pagination, timing and units. Publish schema/fixture before UI integration. |
| Implement | Add service, migrations/indexes and API, or telemetry/event collectors/rollups. Keep provider execution outside request paths where appropriate. |
| Validate | Prove owner isolation, state transitions, retry/dedup semantics and realistic failure cases using isolated fixtures. |
| Connect | Replace preview/sample adapters with real API calls. Missing/uncollected data must remain explicit; never use plausible fake numbers in production. |
| Deliver | Check deployment configuration, workers/schedules, migration/rollback and documentation. Update backlog/TODO and leave next action. |

Initial folder/metadata/search contracts and activity/completion/stream sensors now exist. Remaining work and exact limits: BUILD-STATUS.md; full telemetry F10, owner monitoring F11 and additional commands F12 are incomplete. The analytics metric definitions, sources, event dedup and permission gates are in10. The console is primarily for the project owner/superadmin; ordinary users see their own files/usage only.

Only stop a dependent task when a real external requirement blocks it (access, host/budget decision or unavailable provider). Complete independent work, record the precise blocker and leave contract/tests ready. A missing endpoint by itself is an implementation task, not a reason to abandon the feature.

## Handoff state

The loopback QA launcher runs the same built React app with isolated generated database contents and external provider access blocked. Real provider and deployment validation remain. Keep consumer copy short, owner operations separate and remaining monitoring work explicit. Update BUILD-STATUS/TODO when delivering a slice.
