# P9 Task 8 — axe colour-contrast sweep

Rule: axe-core 4.10.2 `color-contrast` only (WCAG 1.4.3, 4.5:1 body / 3:1 large text).
Scope: every route and sub from `frontend/src/lib/routes.ts` (29 targets × light/dark = 58), at **360×740 and 1280×900**,
with the same opened states as the overflow sweep (`p9-overflow.md`): phone Menu (360 only — the button is hidden at 1280),
account menu, and the per-route `EXTRA` states (Search: Saved, Filters, principal type-ahead open/closed, tag type-ahead
open/closed, results, Grid, a selected hit, Map, List; Filter builder: raw; Reports: Download). A node failing in several
states of one route × theme is counted once. Mock API and data: `p9-harness/mock.mjs` + `mockdata.mjs` (signed-in admin).

**Before** = HEAD `cf02930` (Task 7). **After** = Task 8 (`frontend: every colour from a token; no sub-11px text`).

| | Nodes, 1280 | Nodes, 360 | Route × theme failing |
|---|---|---|---|
| Before | 72 | 72 | 16 / 58 |
| After | **0** | **0** | **0 / 58** |

Dark mode was confirmed applied on every dark run (`html.dark` present), light on every light run.

## Harness
- `p9-harness/axe.mjs <baseUrl> <out.json> <axe.min.js> [width=1280] [route,route…]` (run with `node --experimental-strip-types`).
  Same target list and `EXTRA` states as `sweep.mjs`; injects axe with `page.addScriptTag({ path })` and runs
  `axe.run(document, { runOnly: ["color-contrast"] })` after each state.
- axe-core is **not** a repo dependency. Fetch it outside the repo: `npm pack axe-core@4.10.2` in a scratch dir, untar, pass
  `package/axe.min.js`.
- Recipe: `npm run build`, copy `dist` to the scratchpad, `node mock.mjs <dist> 4714 &`, then
  `node --experimental-strip-types axe.mjs http://localhost:4714 out.json <axe.min.js> 360` (and `1280`).

## Causes of the 72 before-nodes and what fixed them
- **Raw `text-slate-500` with no dark partner** (Jobs → Queues ~40 nodes; Admin panel intros; Account; Jobs → System;
  Filter-builder "Query syntax" toggle; Help "not supported yet" chip): `#62748e` on `#020617` = 4.23:1 in dark.
  Codemod → `text-muted` (7.87:1 on surface, 5.71:1 on surface-3).
- **Text inheriting a dimmed colour from a raw-slate parent** (`<b>` counts, `<span title=…>` DB stats, "Vacuum",
  "items 953.7 MB"): fixed with their parent's `text-muted`.
- **`opacity-60` used to de-emphasise text** (Search: "no extension facets", type-ahead counts): 2.7–3.4:1 in both
  themes. → `text-muted` (on the active `bg-accent/15` row: 6.4:1 light, 6.5:1 dark).
- **Sub-scale `text-[10px]` chips** compounded the above; all now `text-2xs` (11 px).

## Results (route × theme; node counts)

| Route | Theme | States (360) | Before 1280 | Before 360 | After 1280 | After 360 |
|---|---|---|---|---|---|
| `#/search` | light | page, menu, account, saved, filters, principal, principal-closed, tag-suggest, tag-closed, results, grid, select, map, list | 5 | 5 | 0 | 0 |
| `#/libraries` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/admin/users` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/admin/roles` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/admin/access` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/admin/keys` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/admin/auth` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/admin/sessions` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/admin/audit` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/admin/fields` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/admin/presets` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/jobs/queues` | light | page, menu, account | 1 | 1 | 0 | 0 |
| `#/jobs/maintenance` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/jobs/backups` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/jobs/system` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/alerts` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/browse/lib1/` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/timeline` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/reports` | light | page, menu, account, download | 0 | 0 | 0 | 0 |
| `#/agents/fleet` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/agents/enroll` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/agents/groups` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/agents/rollouts` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/taxonomy` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/filter-builder` | light | page, menu, account, raw | 0 | 0 | 0 | 0 |
| `#/help` | light | page, menu, account | 1 | 1 | 0 | 0 |
| `#/about` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/account` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/kit` | light | page, menu, account | 0 | 0 | 0 | 0 |
| `#/search` | dark | page, menu, account, saved, filters, principal, principal-closed, tag-suggest, tag-closed, results, grid, select, map, list | 8 | 8 | 0 | 0 |
| `#/libraries` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/admin/users` | dark | page, menu, account | 1 | 1 | 0 | 0 |
| `#/admin/roles` | dark | page, menu, account | 1 | 1 | 0 | 0 |
| `#/admin/access` | dark | page, menu, account | 1 | 1 | 0 | 0 |
| `#/admin/keys` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/admin/auth` | dark | page, menu, account | 2 | 2 | 0 | 0 |
| `#/admin/sessions` | dark | page, menu, account | 1 | 1 | 0 | 0 |
| `#/admin/audit` | dark | page, menu, account | 1 | 1 | 0 | 0 |
| `#/admin/fields` | dark | page, menu, account | 2 | 2 | 0 | 0 |
| `#/admin/presets` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/jobs/queues` | dark | page, menu, account | 42 | 42 | 0 | 0 |
| `#/jobs/maintenance` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/jobs/backups` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/jobs/system` | dark | page, menu, account | 1 | 1 | 0 | 0 |
| `#/alerts` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/browse/lib1/` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/timeline` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/reports` | dark | page, menu, account, download | 0 | 0 | 0 | 0 |
| `#/agents/fleet` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/agents/enroll` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/agents/groups` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/agents/rollouts` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/taxonomy` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/filter-builder` | dark | page, menu, account, raw | 1 | 1 | 0 | 0 |
| `#/help` | dark | page, menu, account | 1 | 1 | 0 | 0 |
| `#/about` | dark | page, menu, account | 0 | 0 | 0 | 0 |
| `#/account` | dark | page, menu, account | 3 | 3 | 0 | 0 |
| `#/kit` | dark | page, menu, account | 0 | 0 | 0 | 0 |

### Before — every failing node (1280; 360 is the same set)

| Route | Theme | Node | fg on bg | Ratio |
|---|---|---|---|---|
| `#/search` | light | `<span class="opacity-60">no extension facets</span>` | #9199a5 on #ffffff | 2.87 |
| `#/search` | light | `<span class="opacity-60">no extension facets</span>` | #9199a5 on #ffffff | 2.87 |
| `#/search` | light | `<span class="shrink-0 opacity-60">12</span>` | #807aec on #dfdff9 | 2.71 |
| `#/search` | light | `<span class="shrink-0 opacity-60">12</span>` | #807aec on #dfdff9 | 2.71 |
| `#/search` | light | `<span class="opacity-60">no extension facets</span>` | #9199a5 on #ffffff | 2.87 |
| `#/jobs/queues` | light | `<div class="mt-1 text-xs font-medium text-amber-600 dark:text-amber-400" title="Staged pip` | #e17100 on #ffffff | 3.2 |
| `#/help` | light | `<span class="ml-1 rounded bg-slate-100 px-1 py-0.5 text-[10px] font-normal
               ` | #62748e on #f1f5f9 | 4.34 |
| `#/search` | dark | `<span>Query syntax</span>` | #62748e on #020617 | 4.23 |
| `#/search` | dark | `<span class="opacity-60">no extension facets</span>` | #5a6478 on #020617 | 3.38 |
| `#/search` | dark | `<span class="opacity-60">no extension facets</span>` | #5a6478 on #020617 | 3.38 |
| `#/search` | dark | `<span class="shrink-0 opacity-60">12</span>` | #625fb4 on #191e46 | 2.9 |
| `#/search` | dark | `<span class="shrink-0 opacity-60">12</span>` | #625fb4 on #191e46 | 2.9 |
| `#/search` | dark | `<span class="opacity-60">no extension facets</span>` | #5a6478 on #020617 | 3.38 |
| `#/search` | dark | `<span>Query syntax</span>` | #62748e on #020617 | 4.23 |
| `#/search` | dark | `<p class="border-t border-slate-200 p-2 text-xs text-slate-500 dark:border-slate-800">` | #62748e on #020617 | 4.23 |
| `#/admin/users` | dark | `<p class="text-xs text-slate-500">Local and federated accounts. Roles are defined in the R` | #62748e on #020617 | 4.23 |
| `#/admin/roles` | dark | `<p class="text-xs text-slate-500">` | #62748e on #020617 | 4.23 |
| `#/admin/access` | dark | `<p class="text-sm text-slate-500">` | #62748e on #020617 | 4.23 |
| `#/admin/auth` | dark | `<p class="mt-1 text-sm text-slate-500">Configure directory login and single sign-on from t` | #62748e on #0f172a | 3.74 |
| `#/admin/auth` | dark | `<code>FILEARR_*</code>` | #62748e on #0f172a | 3.74 |
| `#/admin/sessions` | dark | `<p class="text-xs text-slate-500">Global timeouts and forced sign-out. Your own sessions a` | #62748e on #020617 | 4.23 |
| `#/admin/audit` | dark | `<p class="text-xs text-slate-500">Login/logout, account lifecycle, permission changes and ` | #62748e on #020617 | 4.23 |
| `#/admin/fields` | dark | `<p class="mt-1 max-w-2xl text-xs text-slate-500">Admin-defined metadata fields. Values are` | #62748e on #020617 | 4.23 |
| `#/admin/fields` | dark | `<code>user_metadata</code>` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="tabular-nums text-slate-500" title="465.7 GB used of 931.3 GB — 465.7 GB (50%` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="tabular-nums text-xs text-slate-500" title="Utilization sampled across ALL co` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<div class="mt-1.5 tabular-nums text-xs text-slate-500" title="Unix run-queue load average` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span title="Whole-database size on disk (pg_database_size): every table, index, and TOAST` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span title="Live backends from pg_stat_activity for this database (active / idle-in-trans` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">active <b class="tabular-nums text-slate-700 dark:text-slate-` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span title="Backends idle inside an open transaction, and the age of the longest such ses` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span title="Age of the longest currently-running query. Amber above 5m (informational)." ` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<b class="tabular-nums">0s</b>` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span title="Shared-buffer cache hit ratio (blks_hit / (hit + read)). Amber below 90% (inf` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span>deadlocks <b class="tabular-nums ">0</b></span>` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span title="Temporary files spilled to disk since the stats were last reset (a sign of wo` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span title="Total procrastinate 'todo' backlog across all queues.">queue backlog <b class` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<div class="mt-1 text-xs text-slate-500" title="Largest tables by TOTAL on-disk size (tabl` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="whitespace-nowrap">items <b class="tabular-nums">953.7 MB</b></span>` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<b class="tabular-nums">953.7 MB</b>` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-xs text-slate-500">files/min avg</span>` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<div class="mt-1 text-xs text-slate-500" title="Weighted average across finished scans in ` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<div class="mt-1 text-xs text-slate-500" title="Total files walked and their total on-disk` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">todo <b class="tabular-nums text-slate-700 dark:text-slate-20` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">doing <b class="tabular-nums text-slate-700 dark:text-slate-2` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">done <b class="tabular-nums text-slate-700 dark:text-slate-20` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-xs text-slate-500">queued</span>` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<div class="mt-1 text-xs text-slate-500">ETA — <!----></div>` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">todo <b class="tabular-nums text-slate-700 dark:text-slate-20` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">doing <b class="tabular-nums text-slate-700 dark:text-slate-2` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">done <b class="tabular-nums text-slate-700 dark:text-slate-20` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">todo <b class="tabular-nums text-slate-700 dark:text-slate-20` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">doing <b class="tabular-nums text-slate-700 dark:text-slate-2` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">done <b class="tabular-nums text-slate-700 dark:text-slate-20` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-xs text-slate-500">pending</span>` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<div class="mt-1 text-xs text-slate-500" title="Thumbnails generated into the cache (rows ` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<div title="How full the ADVISORY thumbnail storage budget is (cache size ÷ budget). Passi` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<b class="tabular-nums">20%</b>` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">todo <b class="tabular-nums text-slate-700 dark:text-slate-20` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">doing <b class="tabular-nums text-slate-700 dark:text-slate-2` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">done <b class="tabular-nums text-slate-700 dark:text-slate-20` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">todo <b class="tabular-nums text-slate-700 dark:text-slate-20` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">doing <b class="tabular-nums text-slate-700 dark:text-slate-2` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="text-slate-500">done <b class="tabular-nums text-slate-700 dark:text-slate-20` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<span class="truncate">Vacuum</span>` | #62748e on #020617 | 4.23 |
| `#/jobs/queues` | dark | `<p class="mt-2 text-xs text-slate-500">` | #62748e on #020617 | 4.23 |
| `#/jobs/system` | dark | `<p class="mb-3 text-xs text-slate-500">Read-only. Environment settings apply at startup, s` | #62748e on #0f172b | 3.74 |
| `#/filter-builder` | dark | `<span>Query syntax</span>` | #62748e on #020617 | 4.23 |
| `#/help` | dark | `<p class="mt-2 text-xs text-slate-600 dark:text-slate-500">The bare <kbd class="rounded bo` | #62748e on #020617 | 4.23 |
| `#/account` | dark | `<p class="text-xs text-slate-500">Signed in as <span class="font-mono">alice</span> <span ` | #62748e on #020617 | 4.23 |
| `#/account` | dark | `<span class="font-mono">alice</span>` | #62748e on #020617 | 4.23 |
| `#/account` | dark | `<p class="text-xs text-slate-500">Revoking a session signs it out on its next request — no` | #62748e on #020617 | 4.23 |
