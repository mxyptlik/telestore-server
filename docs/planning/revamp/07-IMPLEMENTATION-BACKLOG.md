# Implementation backlog — revised file-first plan

Actual build integrated2026-10-21. Read [BUILD-STATUS.md](BUILD-STATUS.md) for per-slice status and remaining gates. F01-F09 and web F13 have implementations; F10-F12/F14 remain partial. The table retains target acceptance, not a completion claim. This replaces the earlier lifecycle-led27-ticket ordering. Engineering detail in01/02/04/05/06 remains available.

| ID | Deliverable | Dependencies | Acceptance |
|---|---|---|---|
| F01 | Contract fixtures and route compatibility | — | Real session/CSRF, upload/download/share/trash responses represented. Correct stale public URL docs. Existing links preserved. |
| F02 | File-first shell and routing | F01 | All files after login. Sidebar, search and upload. Keys/docs secondary, admin separate. Mobile drawer and keyboard navigation work. |
| F03 | Real upload/list/download/preview slice | F02 | Receipt progress and saved outcome correct; queue survives navigation; no duplicate resend after timeout. Safe preview fallback. |
| F04 | Sharing and trash | F03 | Private/link/expiry/revoke agree with backend. Copy after confirmation. Restore private; retention eligibility visible only when needed. |
| F05 | Folders and rename/move contracts | F01 | Owner-scoped folder tree, cycle/duplicate/path validation, parent ownership checks; delete-folder policy explicit; metadata rename avoids provider reupload. |
| F06 | Folders, move/rename and favourites UI | F02,F05 | Refresh preserves hierarchy/favourites; breadcrumbs/deep links, keyboard actions, nested-folder errors handled. |
| F07 | Search, pagination and bulk actions | F03,F05 | Stable name/type/date filters and cursor.10k-file fixture. Per-item bulk outcomes and retry. Cross-owner queries rejected. |
| F08 | SDK docs and API keys | F01,F02 | Public task docs, real SDK examples checked offline, once-only key reveal, secret-free analytics, revoke tested. |
| F09 | Settings and account usage | F02 | Profile/session/preferences work. Real used storage; no hardcoded plan quota. Theme/motion choice persists. |
| F10 | Platform analytics, telemetry and superadmin APIs | F01 | Signups, DAU/WAU/MAU, deduplicated processed files/bytes and current inventory per10. Request/stream metrics, error redaction, traces, worker idle heartbeat, dependency checks, queue age and backup freshness. No fake HTTP metrics from file totals. |
| F11 | Owner dashboard, user analytics, monitoring and alerts | F10 | Superadmin-only overview/users/charts and health/services/uploads/incidents/backups/deployments views use real sources, timestamps and units. Independent alert channel tested. |
| F12 | Admin controls | F11 | Server permissions, preview/execute, state version, idempotency and audit. Reconcile uncertain send before retry. Confirm irreversible operations at action time. |
| F13 | Landing and launch assets | F03,F08 | Concise storage offer, original retro motion, clear storage/SDK CTA, reduced motion, truthful shipped feature copy. |
| F14 | Release checks | F04,F06–F13 | Desktop/mobile/zoom/a11y checks, isolated browser lifecycle, permission tests, load/error drills, restore and rollback rehearsal. |

## Delivery slices

- **First usable release:** F01–F04. Upload, find, view, share, download, trash and restore.
- **Organisation release:** F05–F09. Familiar folders, metadata, search and developer tools.
- **Operations release:** F10–F12. Real monitoring and control, separate from consumer UX.
- **Public launch:** F13–F14 after real integration gates pass.

Estimate after F01 validates contracts; do not treat the previous80–135 engineer-day estimate as an approved budget or a requirement for the lightweight UI. Keep pull requests small and independently reviewable.

## Definition of done

Each slice connects to real contracts, handles loading/empty/error/permission states, includes task-level regression coverage, works on mobile/keyboard, and has rollout/rollback notes. Update this file and TODO.md after each completed slice. Never mark a simulated UI action as implemented backend functionality.

Backend implementation protocol: [agent guide](AGENT-START-HERE.md). Product analytics/access definitions: [owner admin](10-OWNER-ADMIN-ANALYTICS.md). F13 also integrates the logo/favicon pack through production static assets.
