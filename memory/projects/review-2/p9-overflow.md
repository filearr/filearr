# P9 overflow sweep — nothing overflows at 360 px (Task 7)

- Date 2026-12-12. Branch base `703a28a` (Task 6 head). Acceptance (ruling 10): `document.scrollingElement.scrollWidth <= innerWidth` on every route and sub at 360 px, light and dark, with the global `html, body { overflow-x:hidden }` deleted.
- **Tally after the fixes: 58/58 PASS** (29 routes/subs × 2 themes), 0 page errors, `.dark` class matched the theme on every visit.
- Columns: **masked** = the Task 6 build (mask still in `app.css`; the mask clips most of the overflow, so only the timeline still reports); **before** = mask deleted, no fixes; **after** = this commit.

## Harness (reusable — Task 11)
- Scripts are committed in `memory/projects/review-2/p9-harness/` (mock.mjs, mockdata.mjs, sweep.mjs, dtaudit.mjs); copy them next to a built `dist` before running:
  - `mock.mjs <dist> <port> [log]`: serves a production `dist/` (SPA fallback) and a mock `/api/v1`; logs each API call with 200/404 so unmocked GETs show up.
  - `mockdata.mjs`: route table, `[method, regex, (path, body) => json]`. Auth **enabled** with a signed-in **admin** (`GET /auth/me`), so every admin sub and the Account page render. Minimal plausible JSON for each GET the pages make (libraries, users, roles, grants, keys, audit, jobs summary, maintenance, backups, logs, alerts, reports, agents, groups, rollouts, tokens, search hits, principals/tags type-ahead, timeline, about). Strings are deliberately long: paths, filenames, SIDs and user agents.
  - `sweep.mjs <baseUrl> <out.json> [route,route…]` (run with `node --experimental-strip-types`): reads `SUBROUTES` (import) and the `PAGE_LABELS` keys (regex) from `frontend/src/lib/routes.ts` (override: `ROUTES_TS`). Visits every page and sub (`browse` → `#/browse/lib1/`) at 360×740 in a light and a dark `colorScheme` context. Probes the page, then probes again with the phone **Menu** open and the **account menu** open. Per-route extra states are in the `EXTRA` table. **Search:** Saved, Filters, principal type-ahead open and closed, tag type-ahead open and closed, results, Grid, a selected hit (the bulk-edit bar), Map, List. **Filter builder:** raw mode. **Reports:** Download. On failure it lists the outermost elements whose right edge > innerWidth and that are not clipped by an overflow box. The clipping chain follows the containing block, so an abspos `sr-only` span inside a scroll box whose containing block lies outside it is still reported.
  - `dtaudit.mjs <baseUrl>`: lists every kit DataTable per route at 360 and 800 px: columns, table vs cards, and whether the table scrolls inside its box.
  - `cls.mjs <baseUrl> <out.json> [route,…]` (Task 9): layout-shift sweep at 360/768/1280 against `MOCK_DELAY=1 node mock.mjs …`; see `p9-cls.md`.
- Recipe: `npm run build`, copy `dist` to the scratchpad, run `node mock.mjs <dist> 4712 req.log &`, then `node --experimental-strip-types sweep.mjs http://localhost:4712 out.json`. Chromium comes from the pre-installed `playwright` (`chromium.launch()`, no options).

## Results (route × theme)

| Route | Theme | States probed | Masked (Task 6) | Before (mask deleted) | After |
|---|---|---|---|---|---|
| `#/search` | light | page, menu, account, saved, filters, principal, principal-closed, tag-suggest, tag-closed, results, grid, select, map, list | pass | **FAIL** (principal 365)<br>`ul#principal-suggestions "CORP\\photographers-and-media-editors-gr" [right 365, ` | pass |
| `#/libraries` | light | page, menu, account | pass | pass | pass |
| `#/admin/users` | light | page, menu, account | pass | pass | pass |
| `#/admin/roles` | light | page, menu, account | pass | pass | pass |
| `#/admin/access` | light | page, menu, account | pass | pass | pass |
| `#/admin/keys` | light | page, menu, account | pass | pass | pass |
| `#/admin/auth` | light | page, menu, account | pass | pass | pass |
| `#/admin/sessions` | light | page, menu, account | pass | pass | pass |
| `#/admin/audit` | light | page, menu, account | pass | pass | pass |
| `#/admin/fields` | light | page, menu, account | pass | pass | pass |
| `#/admin/presets` | light | page, menu, account | pass | pass | pass |
| `#/jobs/queues` | light | page, menu, account | pass | **FAIL** (page 377, menu 377, account 377)<br>`button "apply to 1200" [right 377, w 50]`<br>`button "apply to 0" [right 377, w 50]` | pass |
| `#/jobs/maintenance` | light | page, menu, account | pass | pass | pass |
| `#/jobs/backups` | light | page, menu, account | pass | pass | pass |
| `#/jobs/system` | light | page, menu, account | pass | pass | pass |
| `#/alerts` | light | page, menu, account | pass | pass | pass |
| `#/browse/lib1/` | light | page, menu, account | pass | pass | pass |
| `#/timeline` | light | page, menu, account | **FAIL** (page 2210, menu 2210, account 2210)<br>`span "UTC, 1,000 items" [right 482, w 1]`<br>`span "UTC, 1,100 items" [right 914, w 1]` | **FAIL** (page 2210, menu 2210, account 2210)<br>`span "UTC, 1,000 items" [right 482, w 1]`<br>`span "UTC, 1,100 items" [right 914, w 1]` | pass |
| `#/reports` | light | page, menu, account, download | pass | pass | pass |
| `#/agents/fleet` | light | page, menu, account | pass | pass | pass |
| `#/agents/enroll` | light | page, menu, account | pass | pass | pass |
| `#/agents/groups` | light | page, menu, account | pass | pass | pass |
| `#/agents/rollouts` | light | page, menu, account | pass | pass | pass |
| `#/taxonomy` | light | page, menu, account | pass | pass | pass |
| `#/filter-builder` | light | page, menu, account, raw | pass | **FAIL** (page 394, menu 394, account 394, …)<br>`div "not TextKindGroupExtensionSizeModifiedCr" [right 394, w 378]`<br>`div "Live results 2 matches Live resultsfilen" [right 394, w 378]` | pass |
| `#/help` | light | page, menu, account | pass | pass | pass |
| `#/about` | light | page, menu, account | pass | pass | pass |
| `#/account` | light | page, menu, account | pass | pass | pass |
| `#/kit` | light | page, menu, account | pass | pass | pass |
| `#/search` | dark | page, menu, account, saved, filters, principal, principal-closed, tag-suggest, tag-closed, results, grid, select, map, list | pass | **FAIL** (principal 365)<br>`ul#principal-suggestions "CORP\\photographers-and-media-editors-gr" [right 365, ` | pass |
| `#/libraries` | dark | page, menu, account | pass | pass | pass |
| `#/admin/users` | dark | page, menu, account | pass | pass | pass |
| `#/admin/roles` | dark | page, menu, account | pass | pass | pass |
| `#/admin/access` | dark | page, menu, account | pass | pass | pass |
| `#/admin/keys` | dark | page, menu, account | pass | pass | pass |
| `#/admin/auth` | dark | page, menu, account | pass | pass | pass |
| `#/admin/sessions` | dark | page, menu, account | pass | pass | pass |
| `#/admin/audit` | dark | page, menu, account | pass | pass | pass |
| `#/admin/fields` | dark | page, menu, account | pass | pass | pass |
| `#/admin/presets` | dark | page, menu, account | pass | pass | pass |
| `#/jobs/queues` | dark | page, menu, account | pass | **FAIL** (page 377, menu 377, account 377)<br>`button "apply to 1200" [right 377, w 50]`<br>`button "apply to 0" [right 377, w 50]` | pass |
| `#/jobs/maintenance` | dark | page, menu, account | pass | pass | pass |
| `#/jobs/backups` | dark | page, menu, account | pass | pass | pass |
| `#/jobs/system` | dark | page, menu, account | pass | pass | pass |
| `#/alerts` | dark | page, menu, account | pass | pass | pass |
| `#/browse/lib1/` | dark | page, menu, account | pass | pass | pass |
| `#/timeline` | dark | page, menu, account | **FAIL** (page 2210, menu 2210, account 2210)<br>`span "UTC, 1,000 items" [right 482, w 1]`<br>`span "UTC, 1,100 items" [right 914, w 1]` | **FAIL** (page 2210, menu 2210, account 2210)<br>`span "UTC, 1,000 items" [right 482, w 1]`<br>`span "UTC, 1,100 items" [right 914, w 1]` | pass |
| `#/reports` | dark | page, menu, account, download | pass | pass | pass |
| `#/agents/fleet` | dark | page, menu, account | pass | pass | pass |
| `#/agents/enroll` | dark | page, menu, account | pass | pass | pass |
| `#/agents/groups` | dark | page, menu, account | pass | pass | pass |
| `#/agents/rollouts` | dark | page, menu, account | pass | pass | pass |
| `#/taxonomy` | dark | page, menu, account | pass | pass | pass |
| `#/filter-builder` | dark | page, menu, account, raw | pass | **FAIL** (page 394, menu 394, account 394, …)<br>`div "not TextKindGroupExtensionSizeModifiedCr" [right 394, w 378]`<br>`div "Live results 2 matches Live resultsfilen" [right 394, w 378]` | pass |
| `#/help` | dark | page, menu, account | pass | pass | pass |
| `#/about` | dark | page, menu, account | pass | pass | pass |
| `#/account` | dark | page, menu, account | pass | pass | pass |
| `#/kit` | dark | page, menu, account | pass | pass | pass |

**Surfaced only once the filter-builder grid was fixed:** Live-results cards on `#/filter-builder` (light and dark). Long unbreakable filenames in the DataTable card `<dd>` measured `right 381`. Fixed in the kit (`dd` gets `break-words`).

## Causes and fixes
| Offender | Cause | Fix |
|---|---|---|
| `#/timeline` (scrollWidth 2210) | Per-bar `sr-only` spans (absolute) took their containing block from outside the `overflow-x-auto` chart box, so they escaped its clip and widened the page. This happened even with the mask on. | `TimelinePage.svelte`: the chart box gets `relative`. |
| `#/jobs/queues` (377) | The queue cards grid was `grid-cols-2` at base. A 158 px card holding the priority stepper pushed its "apply to N" button out. | `QueuesSection.svelte`: `grid-cols-1 sm:grid-cols-2 lg:grid-cols-4`. |
| `#/filter-builder` (394, then 381) | The builder/results grid had no column template, so the implicit `auto` track grew to the content's min-width. Card values then had unbreakable filenames. | `FilterBuilderPage.svelte`: `grid-cols-1 lg:grid-cols-2`. Kit `DataTable` card `<dd class="break-words">`. |
| `#/search` principal type-ahead (365) | The `w-72` listbox is anchored at the input's left edge (x 77). | `SearchPage.svelte`: `w-full sm:w-72` plus the viewport cap. |

Ruling 10 items applied whether or not the sweep flagged them:
- Kit `Field` gets `max-w-full`.
- Kit `Popover` gets `max-w-[calc(100vw-2rem)]`; it was `1rem`.
- The SearchPage tag and principal listboxes, the MapPanel cluster panel (`w-64`) and the tile-URL box (`w-72 max-w-full`) are capped. So are the BulkEditBar `w-44`/`w-48` spans and the FilterBuilder NL box (`min-w-[min(16rem,100%)]`) and `w-56` span.
- `vh` becomes `dvh` in SearchPage (grid `max-h-[65dvh]`, list `height:65dvh`) and MapPanel (`height:65dvh`).
- Form grids now start at `grid-cols-1`: GroupDialog ×4, CustomReportsPage, AlertsPage ×4, KitPage ×2. PresetsPanel already had it. The stat/tile grids that are 2-up on purpose are unchanged.

## DataTables
At 360 px all 30 kit DataTables the sweep reaches are already in card mode (the default `stackBelow="md"`). No 360 px change is needed. At 800 px (md–lg), four 5-column tables scrolled inside their box: Failed jobs (Libraries and Queues), Running jobs and Security events. Each now sets `stackBelow="lg"`. The About page's raw `min-w-[20–36rem]` tables stay horizontally scrolling boxes inside `overflow-x-auto`.

## Kept in app.css
- `input, select, textarea { max-width:100% }`: still needed. Bare inputs inside fixed-width spans aren't covered by the Field fix.
- `.overflow-x-auto { max-width:100%; min-width:0 }`: still needed. It is what keeps every in-flow scroll box inside a flex/grid parent.

## Not exercised
- Dialogs/sheets: they are `position: fixed`, so they can't widen the document. Their own fit at 360 px is outside this sweep.
- Data-dependent states the mock does not produce, e.g. a library diagnose result or an agent detail expansion.
- Widths other than 360 px.
