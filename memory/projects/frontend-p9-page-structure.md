# Frontend P9 — Page structure and mobile (implementation plan)

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Date:** 2026-12-12 · **Rulings:** owner-accepted 2026-12-12 (all thirteen as proposed) · **Spec:** `memory/projects/frontend-review-2.md` §"P9 — Page structure and mobile" + the **P9 checklist** in its P8 status line + items deferred to P9 in the P5/P6 status lines + "Carry-overs still open".
**Branch:** `claude/frontend-p9-page-structure` off `main`.
**Goal:** The four big pages become navigable sub-routes with one owner of their state. The app works at 360 px with no horizontal page scroll and no hidden overflow. Every colour comes from a token and axe reports 0 colour-contrast nodes in both themes. No route shifts layout by more than CLS 0.1. The Search items deferred from P6 are closed.

## Audit (2026-12-12, current `main` 8d92a68)
Two read-only audits. Line numbers below are from that audit; re-check them before editing.
- **Routing:** `routes.ts` matches `#/<name>` exactly against `PAGE_LABELS`, so `#/admin/users` falls back to Search (asserted in `routes.node.test.ts:35`). `routeFromHash` returns `{page, browseLib, browsePath}`, and App diffs those fields at :89 and :198-204. `access.ts` has `PAGE_ACCESS` (admin, agents) and 17 `PANEL_ACCESS` keys. Page chunks are already lazy (`pageLoaders`); sub-routes live inside their page chunk.
- **Tabs:** no page uses the kit `Tabs`, and no tab state is kept in the hash.
- **AdminPage (49 lines):** a flat stack of 9 independent panels (Roles, Rbac, LlmKeys, ApiKeys, ServiceAccounts, Users, AuthProviders, Sessions(admin), Audit). They share no state and have no pollers.
- **JobsPage (1,827 lines):** one `refreshGate` and `usePolling(refresh)` cover summary, failures, maintenance and backups. A separate 1 s `now` ticker re-evaluates the whole page. Features, Updates and Logs panels are mounted at the bottom.
- **LibrariesPage (1,539 lines):**
  - **Custom fields and Presets are still mounted here** (:1393-1394). `CustomFieldsPanel` takes `{libraries}` as a prop.
  - The page itself loads `presetsMeta` for `LibraryEditModal`.
  - The page has a 30 s poller plus per-library SSE streams.
- **AgentsPage (4,414 lines):**
  - **Load and refresh:** one `refreshGate(loadAll)` with `createRefreshKinds` parts (agents, summary, rollouts, sweeps, expanded, tokens, groups), plus a 15 s poller and a 15 s clock.
  - **State clusters:** fleet, effective cache (`invalidateEffective`, 15 call sites spread across fleet, groups and rollouts), commands, enroll, groups (a ~1,000-line dialog), and rollouts (config-group and release).
  - **Cross-section dependencies:** `groups` is used by fleet, enroll and rollouts; `agents` is used by rollouts.
- **Server-paged tables have no sort.** P5 dropped the Agents sort, and no backend list endpoint takes `sort`/`order`. AlertsPage alert events sort only the loaded rows client-side (comment at :1245).
- **Mobile:**
  - `overflow-x:hidden` at ≤640px is still in `app.css`.
  - The nav only wraps: 7–9 links plus a separate utility row.
  - `DataTable` already has a card fallback (`stackBelow`); only Libraries sets `stackBelow="lg"`.
  - About 30 `Field`s use fixed `w-48/56/64` without `max-w-full`, and the global `input{max-width:100%}` rule doesn't cap the Field wrapper.
  - SearchPage popovers: `w-72` at :1884.
  - Plain `vh` remains at SearchPage :2198 and :2276, and MapPanel :565.
  - `PresetsPanel:165` is a two-column form grid with no single-column base.
- **Palette:** ~70% done.
  - About 500 raw palette utilities remain (+215 `dark:`) in 34 files; About, Jobs and Help hold ~55% of them.
  - Most of the rest map mechanically, e.g. `text-slate-600 dark:text-slate-400` → `text-muted` (48×).
  - 22 sub-scale text classes (`text-[9/10/11px]`).
  - Axe: ~180 colour-contrast nodes (post-P5); in dark mode Admin 9, Account 3, Jobs ~50.
- **CLS:** pre-P5 phone CLS was 1.39 on Jobs, 1.17 Admin, 1.07 Libraries, 1.00 Agents and 0.85 Reports/Filter-builder. There has been no capture since P5.
  - The kit has no skeleton.
  - `StateBlock` loading reserves no height (78 uses).
  - The App chunk fallback is a bare "Loading…".
- **Deferred Search items, all still open:**
  - A24: the share link ignores the OS path format and hides the other file actions (ItemDetail :86-88, :536).
  - A25: there are three different "copy path" derivations.
  - A35: the tile grid's Up/Down moves ±1 instead of by a row, with no scrollIntoView; row and tile actions are hover-only.
  - A37: the size slider is linear and the mtime bounds are taken raw (future mtimes are allowed).
  - The virtualised `aria-activedescendant` can point at an unmounted row (SearchPage :1502).
- **Carry-overs:**
  - Open:
    - `announce()` has no timer cancel.
    - `isDark` doesn't follow OS theme changes.
    - The header Theme control is a binary toggle; only Account has System.
    - Jobs elapsed time is not reactive.
    - Breadcrumbs hover colours are raw palette classes.
    - Manifest `theme_color` is static.
    - The maskable icon reuses `icon-512.png`, with no safe zone.
    - Toast focus-move.
  - Done: skip link, Tabs value fallback, accent-text/border-strong contrast, System option on the Account page.

## Rulings (orchestrator; owner-accepted 2026-12-12)
1. **Sub-routes.**
   - Hash form: `#/<page>/<sub>`. `routes.ts` gains `SUBROUTES: Partial<Record<Page, readonly Sub[]>>`, and `routeFromHash` returns `{page, sub, browseLib, browsePath}`.
   - A bare page, or an unknown or forbidden sub, resolves to the first sub the principal may open. App applies that with `history.replaceState`, so Back is never trapped.
   - Browse keeps its own parser. A `?query` stays ignored.
   - Title: `"<Sub> · <Page> · Filearr"`.
   - A sub change announces `"<Sub>"` and focuses the section heading (`h2`, `tabindex=-1`). It does not focus `<main>`, so focus stays near the sub-nav.
2. **Sub-route gating reuses `PANEL_ACCESS`** through a `SUB_PANEL: Record<page/sub, PanelKey | null>` map. There are no new capabilities. `canOpenSub()` and `firstAllowedSub()` live in `access.ts`, and `access.ts` stays the single gate (P8 checklist). A sub whose panels are all hidden is not listed.
3. **Sub-nav is navigation, not ARIA tabs.**
   - A new kit `SubNav`: `<nav aria-label="<Page> sections">` with `<a href aria-current="page">` links, styled as tabs, scrolling horizontally below `sm` (with a fade edge) and never wrapping into the page.
   - Kit `Tabs` stays for in-page, non-routed switches.
4. **Sections:**
   - **Admin:** `users | roles | access | keys | auth | sessions | audit | fields | presets`.
     - `keys` = LLM + API keys + service accounts.
     - `fields` and `presets` move from Libraries.
     - Each Admin sub mounts only its own panels.
   - **Jobs:** `queues` (summary, running, failed) `| maintenance | backups | system` (features, updates, logs).
   - **Agents:** `fleet | enroll | groups | rollouts`.
   - **Libraries** becomes a single page: the library table, recent scans and failed jobs.
5. **One state owner per split page (P8 checklist).**
   - Jobs and Agents move their state into a `.svelte.ts` controller class created once by the page shell and provided via context to the section components. The controller owns `refreshGate`, the poller, `latest()` loaders and (Agents) `invalidateEffective` / epochs.
   - The poll requests only the parts the visible sub renders, plus the header summary. This is a pure `partsForSub(sub)` in `agentsFleet.ts` / `jobsParts.ts`, Node-tested. A forced full refresh is unchanged.
   - The Agents split comes first as a no-UI-change extraction, which is reviewable on its own.
6. **Custom fields and Presets in Admin** fetch their own data. `CustomFieldsPanel` loads the library list itself (cached through `configCache`) instead of taking it as a prop. LibrariesPage keeps loading `presetsMeta` for the modal, and Presets saves invalidate it via `configCache`.
7. **Server sort:**
   - Add it only where the order is user-meaningful and offset-paged: `GET /agents` gets `sort ∈ {name, hostname, platform, status, version, created_at, last_seen}` and `order ∈ {asc, desc}`, with a stable `id` tiebreak and a whitelist (422 otherwise). This uses a shared `backend/filearr/api/_sort.py` helper.
   - Keyset/time-ordered lists (audit, logs, command history, alert events) stay newest-first.
   - **Alert events drop their client-side sort.** Sorting only the loaded page misleads.
   - Failed jobs, scans and reports stay as they are (low value; backlog).
8. **Palette sweep:**
   - A one-off codemod (Node script in the scratchpad, **not committed**) applies the mechanical pair map from the audit. The diff is reviewed file by file.
   - The non-mechanical cases are done by hand: backdrops become a `bg-backdrop` token, amber/emerald/red become `text-warn`/`ok`/`danger` with their `-bg` pairs, and the App skip-link, Sign-out/Theme borders, Help tooltips and Breadcrumbs become kit `Button`/tokens.
   - Sub-scale text becomes `text-2xs` (11 px); `text-[9px]` and `text-[10px]` are not allowed.
   - Target: **0 raw palette utilities** outside `app.css` (a test enforces this) and **0 axe `color-contrast` nodes** on every route, in both themes.
9. **Mobile shell:**
   - Below `sm`, the primary nav collapses into a "Menu" disclosure (button with `aria-expanded`, a full-width link list, closed on navigation and on Escape).
   - The account link, Paths format, Theme and Sign out move into an account `Popover` menu at every width.
   - Theme becomes Light / Dark / System, follows OS changes (a `matchMedia` `change` listener), and sets `<meta name="theme-color">` per theme.
   - Tap targets are ≥ 40 px below `sm`.
10. **Overflow:** fix the overflowing elements instead of masking them.
    - The kit `Field` wrapper gets `max-w-full`.
    - Popovers get `max-w-[calc(100vw-2rem)]`.
    - `vh` becomes `dvh`.
    - Form grids start at `grid-cols-1`.
    - Then **delete the global `overflow-x:hidden`**.
    - Acceptance: `document.scrollingElement.scrollWidth <= innerWidth` on every route and sub at 360 px.
11. **CLS budget 0.1** per route and sub, at 360 / 768 / 1280 px, on the live stack.
    - New kit `Skeleton` (block/lines; `animate-pulse`, which the global reduced-motion rule already stills).
    - `StateBlock` gains `reserve` (min-height) for its loading state.
    - The App chunk fallback renders a page-shaped skeleton.
    - Every async section either reserves height or renders a skeleton matching its final layout.
12. **Search:**
    - A24/A25: one `resolveItemPath(item, copy?, library, format)` in `pathlinks.ts`, used by Search rows, the Copies list and the detail pane. The share link follows the OS format preference and never hides the other file actions.
    - A35: the tile grid moves Up/Down by the measured column count (a `ResizeObserver` reading `grid-template-columns`) and calls `scrollIntoView({block:"nearest"})`. Row and tile actions are always visible on `(hover: none)`.
    - A37: the size slider uses a log scale (pure `logScale.ts`, tested). mtime bounds are clamped to `[1970-01-02, now]`, and out-of-range items stay reachable through the DSL.
    - Virtualised active descendant: on a selection change, `scrollToIndex` first, and set `aria-activedescendant` only once the row is mounted (`tick()` plus a presence check). Otherwise it is unset.
13. **Toast focus-move: closed as "won't do".** Status messages must not move focus (WCAG 4.1.3). Any toast action must also be reachable from the page it reports on. **Maskable icon and manifest `theme_color` move to P10** (PWA).

## P9 checklist (from the P8 status line — applies to every task)
- `access.ts` is the single gate; every new route and sub has an entry and a test.
- The Agents split keeps one `refreshGate` with the forced-full vs poll parts and the effective-cache `invalidate()` wiring.
- Versioned editors send `if_version = latest_version`.
- Every mutation goes through `send()` (Origin check).
- Any new secret-bearing field joins `SECRET_BINDINGS` on both server and client.

## Global constraints
- Svelte 5 runes, Tailwind 4, bits-ui 2.18. **No new npm dependencies.** **Never add `svelte-ignore`.** Tokens only. Kit components for every control and state.
- Every task leaves green, run from `frontend/`: `npm run check` (0/0) · `npm run check:tests` · `npm test` · `npm run build`. Backend tasks, from `backend/`: touched pytest modules + `uv run ruff check filearr tests`; the full suite at acceptance.
- Pure logic first with Node tests (show RED → GREEN in the report). Behaviour moves are verbatim: a split task changes no copy, no request and no state transition unless a ruling says so.
- One commit per task, prefixed `frontend:` or `backend:`. The bundle stays within +5% of `main` per route chunk (`npm run build` table in each report).

## Review focus
1. Deep links: `#/admin/audit`, `#/jobs/backups` and `#/agents/groups` open directly, have the right title, and survive reload. Back and Forward walk subs. An editor opening `#/admin` lands on a sub they may see, or on the "needs admin" StateBlock. Never a 403 banner.
2. On `#/agents/fleet`, an agent going offline shows within one poll. A group publish on `#/agents/groups` invalidates the effective config shown when switching back to fleet. On `#/agents/enroll` the poll doesn't fetch the expanded-row effective config.
3. At 360 px, on every route and sub: no horizontal page scroll with `overflow-x:hidden` removed, the nav is reachable via Menu, and the account menu holds Paths, Theme and Sign out.
4. axe: 0 `color-contrast` nodes in light and dark across all routes and subs. Grep finds no raw palette utilities outside `app.css`.
5. CLS ≤ 0.1 on Jobs, Admin, Libraries, Agents and Reports at phone width.
6. Search: Copy path is identical across row, Copies and detail for the same item and format. Grid Up/Down moves one row on a 4-column layout. The size slider reaches both 1 KB and 100 GB.

---

## Task 1: Sub-route core
**Files:** `lib/routes.ts`, `lib/access.ts`, `App.svelte`, new `lib/ui/SubNav.svelte` (+ export, + KitPage demo), `tests/routes.node.test.ts`, `tests/access.node.test.ts`.
- [ ] `SUBROUTES`, `SUB_LABELS`, `routeFromHash` → `sub`, `subHash(page, sub)`, `pageTitle(page, sub?)`. Update the 6 deepEqual assertions and add cases: bare page, unknown sub, `?query`, encoded segments, Browse unaffected.
- [ ] `SUB_PANEL` map, `canOpenSub`, `firstAllowedSub` (auth-disabled hides session-admin subs). Tests per role: viewer, editor, admin, auth off.
- [ ] App: `sub` in `$state`, diffed in `onHashChange`. A `replaceState` normalises a missing or forbidden sub. Title effect, and a sub-change announce + heading focus (ruling 1). Pass `sub` to Admin, Jobs and Agents.
- [ ] `SubNav` kit component (ruling 3), shown in `#/kit`.
- [ ] Commit `frontend: sub-routes with per-sub access, titles and focus`.

## Task 2: Admin sub-routes (+ fields and presets move)
**Files:** `AdminPage.svelte`, `LibrariesPage.svelte`, `CustomFieldsPanel.svelte`, `PresetsPanel.svelte`, `lib/configCache.ts`.
- [ ] AdminPage renders `SubNav` and only the panels of the active sub. Each sub has an `h2`.
- [ ] Move `CustomFieldsPanel` and `PresetsPanel` to `fields` and `presets` (ruling 6). CustomFields fetches libraries itself. Presets saves invalidate the cache LibrariesPage reads for `presetsMeta`.
- [ ] `PresetsPanel:165` → `grid-cols-1 sm:grid-cols-2`.
- [ ] Commit `frontend: Admin sections as sub-routes; custom fields and presets move to Admin`.

## Task 3: Jobs sub-routes + controller
**Files:** `JobsPage.svelte` → shell; new `lib/jobs/JobsController.svelte.ts`, `lib/jobs/{Queues,Maintenance,Backups,System}Section.svelte`, `lib/jobs/ElapsedTime.svelte`, `lib/jobsParts.ts` + test.
- [ ] Controller owns the gate, poller, `latest()` loaders, rate samples and the backup track timer. It is provided via context.
- [ ] `partsForSub(sub)`, tested. The poll fetches the summary plus the visible sub's parts. A forced refresh fetches everything.
- [ ] Sections move verbatim. Delete the page-wide 1 s ticker; `ElapsedTime` ticks on its own and pauses when the tab is hidden.
- [ ] Commit `frontend: Jobs split into queues, maintenance, backups and system`.

## Task 4a: Agents state extraction (no UI change)
**Files:** `AgentsPage.svelte`, new `lib/agents/AgentsController.svelte.ts`, `lib/agentsFleet.ts` + test.
- [ ] Move every state cluster and its actions into the controller: agents, summary, effective cache and epochs, commands, tokens/installer, groups, rollouts, and release rollouts. The page renders from the controller unchanged.
- [ ] `invalidateEffective` is a single method. Grep shows no direct epoch or cache writes outside the controller.
- [ ] Evidence: the P8 acceptance flows 2 and 4 re-run on the live stack, unchanged.
- [ ] Commit `frontend: Agents state moves into one controller`.

## Task 4b: Agents sub-routes
**Files:** `AgentsPage.svelte` → shell; new `lib/agents/{Fleet,Enroll,Groups,Rollouts}Section.svelte`, `lib/agents/GroupDialog.svelte`.
- [ ] Sections and the config-group dialog move out of the page verbatim.
- [ ] `partsForSub` for agents, tested (enroll needs tokens + groups; groups needs groups + rollouts; fleet needs agents + expanded + summary; rollouts needs rollouts + agents + groups).
- [ ] Commit `frontend: Agents split into fleet, enroll, groups and rollouts`.

## Task 5: Server sort for agents; honest alert events
**Files:** `backend/filearr/api/_sort.py` (new), `api/agents.py`, tests; `api.ts`, `lib/agents/FleetSection.svelte`, `AlertsPage.svelte`.
- [ ] `_sort.py`: whitelist → `ORDER BY col, id`, with 422 `{code:"bad_sort"}`. Pytest covers each key, nulls last and paging stability.
- [ ] Fleet DataTable sortable through the server (sort in the hash query, `?sort=last_seen&order=desc`).
- [ ] Remove the client sort from alert events.
- [ ] Commits `backend: sort and order on GET /agents` · `frontend: Agents table sorts on the server; alert events newest-first`.

## Task 6: Mobile shell and theme
**Files:** `App.svelte`, `lib/theme.svelte.ts`, `lib/announce.svelte.ts`, new `lib/ui/AccountMenu.svelte` (or composed from `Popover`), tests for any pure helper.
- [ ] Nav "Menu" disclosure below `sm`; account menu (ruling 9); tap targets.
- [ ] Theme Light/Dark/System in the header; `matchMedia` change listener; `theme-color` meta. `isDark` becomes reactive.
- [ ] `announce()` stores and clears its timer (repeat announcements are not swallowed).
- [ ] Commit `frontend: compact nav and account menu on phones; three-way theme that follows the OS`.

## Task 7: Overflow fixes, then remove the mask
**Files:** `lib/ui/Field.svelte`, `lib/ui/Popover.svelte`, `SearchPage.svelte`, `map/MapPanel.svelte`, `BulkEditBar.svelte`, `FilterBuilderPage.svelte`, `app.css`, and the pages Playwright flags.
- [ ] Ruling 10, item by item. Check each `DataTable` at 360 px: set `stackBelow` where columns exceed ~4.
- [ ] Delete `html, body { overflow-x:hidden }`. Run a Playwright overflow sweep (every route and sub, both themes, 360 px), saving `review-2/p9-overflow.md`.
- [ ] Commit `frontend: nothing overflows at 360 px; drop the overflow mask`.

## Task 8: Palette → tokens; readable text sizes
**Files:** the 34 files from the audit, `app.css` (`--backdrop`, any missing pair tokens), new `tests/palette.node.test.ts`.
- [ ] Run the codemod (ruling 8) and review the diff per file. Hand-fix the non-mechanical cases and the 22 sub-scale text classes.
- [ ] `palette.node.test.ts`: fails on any `(bg|text|border|ring|divide|from|to)-(slate|gray|zinc|neutral|stone|red|amber|yellow|green|emerald|sky|blue|indigo|white|black)` utility in `src/**/*.{svelte,ts}`.
- [ ] axe: 0 `color-contrast` nodes on all routes and subs, both themes. Save `review-2/p9-axe.md`.
- [ ] Commit `frontend: every colour from a token; no sub-11px text`.

## Task 9: CLS budget
**Files:** new `lib/ui/Skeleton.svelte`, `lib/ui/StateBlock.svelte`, `App.svelte`, Admin panels, Jobs/Libraries/Agents/Reports/Filter-builder/Taxonomy sections.
- [ ] Ruling 11. Measure first (Playwright `PerformanceObserver` layout-shift, 3 widths), fix the biggest shifts, re-measure. Save `review-2/p9-cls.md` with before and after per route.
- [ ] Commit `frontend: reserve space for async sections; CLS under 0.1 on every route`.

## Task 10: Search deferred items
**Files:** `lib/pathlinks.ts` + test, `ItemDetail.svelte`, `Breadcrumbs.svelte`, `SearchPage.svelte`, new `lib/logScale.ts` + test, `lib/searchKeys.ts` + test.
- [ ] A24/A25 `resolveItemPath`, with vectors covering every library-share / native / copy combination × format.
- [ ] A35 column-aware grid keys and `(hover: none)` actions. A37 log size scale and clamped mtime. Virtualised active descendant (ruling 12).
- [ ] Review-2 P9 Search presentation items: check each before building and skip any already done. The items are: results frame sized to content; library + relative path; size/date columns; larger thumbs; result count as real text; detail modal centred; permissions paragraph collapsed.
- [ ] Commit `frontend: one path resolver; grid keys by row; log size slider; active descendant stays valid`.

## Task 11: Acceptance
- [ ] Live stack (`review-2/live-stack.md` recipe). Review-focus flows 1–6, axe both themes × 3 widths, CLS and overflow sweeps. Write `review-2/p9-acceptance.md`.
- [ ] Full backend suite + frontend suite. Whole-branch review → one fix wave.
- [ ] Update the `frontend-review-2.md` status line for P9, with the P10 checklist.

**Outcome (2026-12-12):** all tasks done on `claude/zealous-hypatia-yq43ut` (PR #42); acceptance `review-2/p9-acceptance.md` (6/6 flows, axe 0, overflow 58/58, CLS ≤ 0.081 after the fix wave). Status and parked items: `frontend-review-2.md` P9 status line.

## Backlog (not P9)
- Server sort for failed jobs, scans and reports.
- Maskable icon and dynamic manifest `theme_color` (P10).
- SearchPage file split: not required by any ruling; revisit if Task 10 grows it past ~2.5k lines.
