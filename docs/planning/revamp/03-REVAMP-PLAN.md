# TeleStore frontend revamp — revised plan

**Product:** a file storage service for everyday users, with an SDK developers can embed in their products. Owner correction, 2026-10-20. This replaces the rejected Switchboard/lifecycle-led direction. The architecture record remains engineering context.

## Existing frontend → proposed experience

| Current source | Keep | Change |
|---|---|---|
| `UploadedFilesPage.tsx` | Upload, share expiry, private/public access, download, soft delete | Files become the first screen. Replace large cards full of IDs and links with grid/list, preview panel and contextual actions. Compact Upload button; queue tray appears during uploads. |
| `DashboardHomePage.tsx` | Recent files and actual storage totals | All files is the default destination. Remove summary dashboard as mandatory first step. |
| `DashboardLayout.tsx` | Persistent navigation, account/settings | All files, Recent, Shared, Starred, Trash. Developer docs and keys are secondary. Admin is separate. |
| `RecycleBinPage.tsx` | Restore, retention rules, recovery | Call it Trash. Filename, deleted date, restore action. Advanced replica details belong in admin. |
| `DocsPage.tsx` | Real SDK methods and working examples | Public, task-based docs with left navigation, reading column, code, next page. Strands is the structure reference. |
| `ApiKeysPage.tsx` | Masked keys, once-only reveal, revoke | Developer tools section. No key controls in the normal file workflow. |
| `AnalyticsPage.tsx` | Useful account usage | Separate genuine account usage from application monitoring. No fabricated request metrics from file counts. |
| `SettingsPage.tsx` | Profile, sessions, preferences | Compact settings forms. No infrastructure details. |
| `LandingPage.tsx` | Sign in, product access, SDK path | Short copy, large type, original retro desktop motion; clear routes to storage and developer docs. |

This table records the migration from the former frontend. Those unused screens and the offline review harness are now removed; see [feature parity](../../development/FRONTEND.md). The current React app is authoritative.

## Navigation

| Area | Primary navigation | Default |
|---|---|---|
| Website | Product, Developers, Docs, Log in, Open TeleStore | Clear consumer storage offer |
| Storage | All files, Recent, Shared, Starred, Trash | All files |
| Secondary | Settings, Developer docs → API keys | Task-specific pages |
| Admin | Overview, Services, Uploads, Incidents, Backups, Deployments, Audit | System health |

Preserve old routes through redirects. Store folder, search, sort and selection-relevant navigation in URLs. Admin checks remain server-side. Do not turn an ordinary account into an operator by changing navigation.

## Screens and interactions

| Screen | Main task | Content / behavior |
|---|---|---|
| All files | Find or add a file | Folder row, file grid/list, search, type/sort controls. Name, thumbnail/type, size and modified date. Selection reveals bulk actions. |
| Folder | Browse related files | Breadcrumb, folder title, upload/new folder, contents. Back preserves prior position. |
| Preview | Read or inspect | Side panel on desktop, full-height sheet on mobile. Preview, name, size, location, share/download. IDs in expandable technical details only. |
| Uploads | Add files without leaving the page | Button and drag/drop. Tray with per-file progress, retry failed, dismiss completed. Keep receiving/saving distinction internal unless attention is needed. Plain states: Uploading, Saving, Ready, Failed. |
| Share | Give someone a link | Only you / Anyone with link, expiry, Copy link, revoke. Copy becomes available after server confirms the setting. No team invite UI until team ACL exists. |
| Recent | Return to work | Recently modified/uploaded files, same actions as library. |
| Shared | Manage outgoing links | Files the owner shared. Do not imply incoming collaboration, invited users or editor/viewer permissions. |
| Starred | Quick access | User-owned favourites; server persistence needs new metadata. |
| Trash | Recover a file | Deleted date, recovery deadline, Restore. Permanent deletion only in an explicit supported flow. Restore is private. |
| Settings | Manage account | Profile, sessions, theme/motion. Storage used from server; show a capacity limit only when configured. |
| API keys | Connect an app | Create, once-only copy, masked list, last used, revoke. |
| SDK docs | Integrate quickly | Install → create key → first upload/download → sharing → errors → reference. Public reading, sign-in only for key creation. |
| Admin | Operate the application | Service health, real latency/errors, queue age, incident timeline and authorised controls. See detailed monitoring spec. |

## Ordinary language

Use **files, folders, upload, share, download, move, rename, trash, restore**. Keep job leases, transport markers, fencing, replica suppression and reconciliation out of normal screens. Show a short issue and next action when needed: “This upload is taking longer. We’re checking it.” Technical evidence belongs in expandable admin details.

One primary action per task. One brief sentence beneath a heading only when it helps. No product manifesto, repeating warnings, hypothetical disclaimers or safety explanations in page chrome. The prototype has one small sample-data indicator; production removes it.

## Backend delivery map

| Capability | Current implementation | Required extension |
|---|---|---|
| Upload/download/share/trash/restore | Present | Preserve auth, receipts, durable status and retention semantics |
| Folders and moving | Not present as owner hierarchy | Folder model, parent relation, ownership, cycle prevention, move/delete semantics |
| Rename and starred | Not exposed as complete owner metadata flow | Owner-scoped update endpoints, validation, persisted favourites |
| Search/pagination/sort | Current file collection response | Cursor pagination, type/name/sort filters, stable ordering |
| Thumbnails | Basic MIME/content delivery | Safe thumbnail jobs, bounded image/video work, cache policy; icon fallback |
| Bulk actions | Individual operations | Per-item outcomes, retained selection, partial-failure retry |
| Admin monitoring/control | Partial domain evidence | Real telemetry and permissioned APIs in 04/05 |

Prototype-only folders, favourites, rename/move and local uploads are intentional design demonstrations. Record this here, not in repeated product warnings.

## States and responsive rules

- Loading: stable skeleton grid/list; retain usable controls.
- Empty: “Nothing here yet” + Upload files. Search empty: “No files found” + clear query.
- Failure: short inline error + Retry. Do not replace files already loaded with an empty state.
- Upload timeout: retain operation, inspect status; avoid creating a duplicate upload.
- Desktop: persistent sidebar, four file columns when space permits, preview panel.
- Tablet: three/two columns; preview overlays without forcing unreadable cards.
- Mobile: two columns, search at top, navigation drawer, touch actions, contained table scroll.
- Keyboard: file actions reachable, Escape closes overlays, focus returns, labelled checkboxes, visible focus, slash focuses search.
- Motion: short entry/selection response; marketing retro-window sequence lasts under3s, no perpetual CRT flicker. Reduced motion shows final state.

## Implementation order

1. Match real file contracts and establish the file-first shell.
2. Ship upload/list/download/share/trash as one working vertical slice.
3. Add folders, move/rename, favourites and paginated search.
4. Build public SDK docs and key management.
5. Add admin telemetry/monitoring and guarded control workflows separately.
6. Complete responsive/accessibility checks and deployment/restore drills.

Detailed work packages: [implementation backlog](07-IMPLEMENTATION-BACKLOG.md). Technical contracts: [05](05-API-CONTRACTS.md). No production source changes are part of this preview revision.
