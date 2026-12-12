# P9 page structure acceptance — review-focus flows 1–6, axe, CLS, overflow (Task 11)

- Date 2026-12-12. Branch head `054def6` (Tasks 1–10). Live stack built from `live-stack.md`; everything bound to 127.0.0.1 and stopped at the end.
- **Tally: 3/6 review-focus flows PASS** (1, 2, 6). **FAIL: 3** (Browse overflows at 360), **4** (43 `color-contrast` nodes on Agents → Fleet at 360 while its first load finishes), **5** (CLS over 0.1 on Reports, Jobs → System and Admin → Custom fields at phone width). Every failure is reproducible on the live stack and **passes on the mock harness**. The mock data is shorter than the live data and lacks it in places, which is what hid them. Nothing in product code was changed.
- Suites at head: backend **3838 passed** (`uv run pytest -q`, PG 16, 6 min 9 s), `ruff` clean; frontend `check` 0/0, `check:tests` clean, `npm test` **1170/1170**, `build` ok; agent `go vet` clean, `go test ./...` **27/27 packages ok**.

## Stack

| Component | Status | How |
|---|---|---|
| PostgreSQL 16 | up | `/usr/lib/postgresql/16/bin`. Run as the `postgres` OS user with its data dir in `/var/tmp/t11pg` (no `unshare` needed), on 127.0.0.1:5433, trust auth. DB `filearr` (role `filearr`, superuser) with the `uuidv7()` shim before `init_db.py`. The same server hosted the pytest databases (`FILEARR_TEST_DATABASE_URL`). |
| Meilisearch v1.53.1 | up | `mirror.gcr.io` manifest → amd64 layers with curl → run through the image's `ld-musl-x86_64.so.1`, on 127.0.0.1:7700, with a random master key. |
| API + worker | up | `backend/.venv` uvicorn on :8000 and procrastinate `worker --concurrency 4`. Env as in `live-stack.md`: auth **enabled**, agents enabled, semantic off. |
| Frontend | up | `vite build` of head → `vite preview` on :4173, which proxies `/api`. A `main` build (`git archive main`) on :4174 was used for one comparison (6d). |
| Agent | **not real** | No step-ca, so `POST /agents/register` returns 503 by design. Flow 2 agents were made through the enrollment API instead; see flow 2. |
| Docker | absent | Not needed. |

Seed (`p9-harness/seed_live.py`, `seed_agents.py`, `seed_copies.py`):
- Users: admin (made through `POST /auth/bootstrap`), `editor` (global role `user`) and `viewer`. The passwords are random and live in a mode-600 scratch file. Scripts read them from the env.
- Libraries:
  - **Sample Media**: 22 files. Unicode folders, `100% done #1 & more.txt`, a 180-character filename, WAVs, a 2 MB `.bin`, a dotfile (excluded), and `photo_03.png` duplicated into `Docs/dupes/`. Share prefix `smb://nas.lan/media`.
  - **Archive**: a third copy of `photo_03.png`. Share prefix `smb://backup.lan/archive`.
  - **Size test**: `hash_policy` `quick_only`, holding a 1024-byte file and a sparse 100 GiB file.
- Agents:
  - Config group **Fleet A** (`log_level` info) and 2 enrollment tokens for it, both minted through the admin API.
  - Each token was consumed by `agentsync.register_agent`, the function behind `/agents/register`, giving agents `alpha` and `beta` (pending, both in Fleet A).
  - `alpha` was activated in SQL: a cert fingerprint was bound and `last_seen_at` set to now.

Harness gotcha (fixed in the scripts): session cookies rotate every 10 min, and the old token only lives through a short grace window. A Playwright storage state therefore goes stale once another browser context with the same cookie rotates it. `login.mjs` mints a fresh session before each run, and runs that share a state never overlap.

## Flow table

| # | Review focus | Result | Evidence |
|---|---|---|---|
| 1 | Deep links, titles, reload, Back/Forward, non-admin `#/admin` | **PASS** (25/25 checks, `f1-deeplinks.mjs`) | `#/admin/audit`, `#/jobs/backups` and `#/agents/groups` opened cold give titles "Audit · Admin · Filearr", "Backups · Jobs · Filearr" and "Groups · Agents · Filearr", with the SubNav `aria-current` on that sub. All the same after reload. SubNav users→audit→sessions, then Back, Back, Forward, Forward walks sessions/audit/users/audit/sessions with matching titles; Back from jobs/system returns to jobs/backups. Editor and viewer on `#/admin`, `#/admin/audit`, `#/agents` and `#/agents/groups` get the "This page needs the admin role." StateBlock. On `#/jobs` and `#/jobs/backups` they land on `#/jobs/queues` ("Queues · Jobs · Filearr"). Admin and Agents are absent from their nav. **0 responses with 401/403** for any of the 3 users, and no 403 or "forbidden" text in `main`. |
| 2 | Agents: offline within one poll; group publish invalidates effective config; Enrollment poll does not fetch it | **PASS** (5/5, `f2-agents.mjs`) | **(a)** `alpha` shows online. `last_seen_at` was aged 10 min in SQL, and the row read "offline 10 min ago" (Disconnected tile 1) **14.2 s** later, after one `GET /agents` (poll 15 s). **(b)** On Fleet, `alpha` details → Effective configuration showed `Global v1 → Fleet A v1`, generation 2. Then on Groups: edit Fleet A → Log level → debug → "Save & apply now" → "Apply to 2 agents". Switching back to Fleet re-fetched `GET /agents/{alpha}/effective-config` (1×) and showed `Fleet A v2`, generation 3, with debug. **(c)** With `alpha` still expanded, 17 s on Enrollment made only `GET /agents/enrollment-tokens` ×2 and `GET /agents/config-groups` ×2: the switch load plus one tick. **0** requests to `/agents/{alpha}/…`. |
| 3 | 360 px: no horizontal scroll with no mask; nav via Menu; account menu holds Paths, Theme and Sign out | **FAIL** (56/58 route×theme) | `sweep.mjs` on the live stack as admin (29 targets × light and dark; the page plus Menu and account-menu states). **Fails on `#/browse/<lib>/`, light and dark: `scrollWidth` 406 > 360.** Everything else is 360. Shell: on all 58, Menu shows 9 nav links, and the account menu adds a visible Paths select, Theme group and Sign out (counted before and after opening). Viewer spot check (5 routes × 2 themes): pass, 7 links. Skipped live because the data is absent: Search principal and tag type-ahead, and Reports Download. The mock covers them (Task 7). |
| 4 | axe: 0 `color-contrast` in light and dark on all routes and subs; no raw palette utilities | **FAIL** (transient) | Grep for `(text\|bg\|border\|ring\|…)-(slate\|gray\|…\|white\|black)(-NNN)?` outside `app.css`: **0 hits**. axe 4.10.2, **all default rules**, 58 scans per width (29 targets × 2 themes, opened states as the sweep). **768: 0 nodes. 1280: 0 nodes.** **360: `color-contrast` 43 (Agents → Fleet, light), `scrollable-region-focusable` 2 (About, light and dark).** An earlier 360 run had 0 `color-contrast`: the 43 depend on when the scan lands, and were reproduced deterministically (below). |
| 5 | CLS ≤ 0.1 on Jobs, Admin, Libraries, Agents and Reports at phone width | **FAIL** | Live, cold load at 360 (light/dark): **Reports 0.463/0.463**, **Jobs → System 0.314/0.314**, **Admin → Custom fields 0.142/0.142**. Libraries 0.025; Agents ≤ 0.009; every other Admin sub ≤ 0.081, every other Jobs sub ≤ 0.044. All 17 sub switches 0.000. Same pages on the mock (`MOCK_DELAY=1`): all ≤ 0.064, so the floors fit mock data, not real data. Each trace is in Failures below. |
| 6 | Search: one copy path across row, Copies and detail; grid Up/Down one row at 4 columns; size slider reaches 1 KB and 100 GB | **PASS** (8/8 focus checks, `f6-search.mjs`) | **Copy path** (clipboard read back), in both smb:// URL and Windows UNC formats (picked in the account menu): for `Sample Media/Docs/dupes/photo_03.png` and `Archive/Old Photos/photo_03 (copy).png`, the Search row, the Copies list in the original's detail (shown text and copied text) and the copy's own detail breadcrumb Copy path are **all identical**. Examples: `smb://backup.lan/archive/Old Photos/photo_03 (copy).png` and `\\nas.lan\media\Docs\dupes\photo_03.png`. **Grid** at 900 px has 4 measured columns and 8 tiles: Down 0→4, Up →0, Right →1, Down →5, and `aria-activedescendant` always resolves. **Size slider**: on `sizetest`, the bounds read 1 KB – 100 GB. Dragging min to the right end gives 100 GB (`size_gte=107374182400`); dragging max to the left end gives 1 KB (`size_lte=1024`). 0 page errors. Extra finding 6d (pre-existing) below. |

## axe by rule (live, admin, all rules)

| Width | Scans | Signed in | `color-contrast` | `scrollable-region-focusable` | Other rules |
|---|---|---|---|---|---|
| 360 | 58 | 58 | **43** (Agents → Fleet, light; transient) | 2 (About, light + dark) | 0 |
| 768 | 58 | 58 | 0 | 0 | 0 |
| 1280 | 58 | 58 | 0 | 0 | 0 |

Node counts are distinct (rule × target) per route × theme. Dark was applied on every dark scan (`html.dark`).

## Failures (for the fix wave)

1. **F3 — Browse list row overflows at 360** (flow 3).
   - Steps: 360×740, `#/browse/<Sample Media>/` (or `Docs`, `Docs/Reports`): any file whose name truncates.
   - Expected: `scrollWidth` 360. Actual: 406. The outermost offender is the row's "Rescan …" ghost button (right edge 406, width 58), pushed past the edge. Folders whose names do not truncate (Photos/2024/Summer, Família & Amigos) pass.
   - Shots: `shots/p9-acceptance/fail-browse-360-light.png`, `browse-Docs_Reports.png`.
   - Suspected: `frontend/src/lib/BrowsePage.svelte` ~459–482, the list row `div.flex` > `button.flex.w-full`. The button has no `min-w-0`, so the thumb, the category chip and the shrink-0 size/date cannot give way and the `truncate` name stops shrinking.
   - The mock missed it because the Task 7 browse data had no admin Rescan column next to a truncating name.
2. **F4 — loading dim fails contrast on Agents → Fleet** (flow 4).
   - `DataTable` puts `opacity-60` on the rows (`tbody`) or cards (`ul`) while `loading`, and Fleet passes `loading={!c.loaded}`. The controller fills `agents` before `summary` and `sweeps` finish, so the rows render dimmed until the whole first refresh lands.
   - At 60 %, muted text measures 2.79:1 (light, cards), 2.87:1 (light, table), 3.17–3.38:1 (dark). Pending badge: 2.33:1.
   - Reproduce: `axe-loading.mjs` holds `/agents/summary` for 3 s. It gives 43 nodes at 360 and 27 at 1280, in **both** themes.
   - Shots: `shots/p9-acceptance/fail-axe-loading-360-light.png`, `fail-axe-loading-1280-dark.png`.
   - Suspected: `frontend/src/lib/agents/FleetSection.svelte:983` (`loading={!c.loaded}` while rows are shown), `AgentsController.svelte.ts` `refresh()` (sets `loaded` after summary and sweeps), and `frontend/src/lib/ui/DataTable.svelte:215,271` (opacity dim, kit-wide). Every DataTable that shows rows while `loading` has the same exposure.
3. **F4b — About: `scrollable-region-focusable`** at 360, light and dark.
   - Element: `section:nth-child(7) > .overflow-x-auto`. A horizontally scrolling box with no focusable content, so keyboard users cannot scroll it.
   - Not `color-contrast`; WCAG 2.1.1.
   - Suspected: `frontend/src/lib/AboutPage.svelte`, the 7th section's `overflow-x-auto` wrapper (needs `tabindex="0"` plus a label, or no scroll box).
4. **F5 — CLS over 0.1 on live data** (flow 5, plus the new Search results route). Traces come from `cls-trace.mjs`. "→0/0" means the element was pushed out of the viewport.
   - **Reports 0.463 / 0.558 / 0.555** (360/768/1280). At 168 ms the report list from `GET /reports` (~4.7k px of real reports) replaces the reserved `min-h-38` loading block. "Select a report", "Custom reports" and "Scheduled reports" go from y 300–637 to off-screen. Suspected `frontend/src/lib/ReportsPage.svelte:310` (`reserve="min-h-38"`; the mock list was short).
   - **Jobs → System 0.314 / 0.270–0.287 / 0.084–0.190.** When `/system/features` arrives (142 ms), the Features panel grows and pushes Updates (y 457) and Logs (y 597) off-screen. Suspected `frontend/src/lib/FeaturesPanel.svelte` (no reservation) via `jobs/SystemSection.svelte:13`.
   - **Admin → Custom fields 0.142 / 0.103–0.113 / 0.016.** The phone reserve `min-h-[22rem]` is taller than the real (empty) list, so the "Add custom field" heading and form move **up** from below the fold (y 450/482). Suspected `frontend/src/lib/CustomFieldsPanel.svelte:260`.
   - **`#/search?q=photo` 0.299 / 0.292 / 0.387–0.431** (route added per Task 10). Two shifts as the first results land: the category facet chips push the results box from y 284 to 436, then the library chips push it to 510. Suspected `frontend/src/lib/SearchPage.svelte` facet chip rows, which have no reserved height while the first query is in flight. The mock passes this route (≤ 0.050).
5. **6d (extra, pre-existing) — a keyboard End/Home as the first size-slider change snaps the slider back.**
   - Steps: `#/search?q=sizetest` → Filters → focus "Minimum file size" → End.
   - Expected: slider at 100 GB, one search.
   - Actual: the search is sent **twice** with `size_gte=107374182400`, the slider shows 1 KB again, and a pending chip "size ≥ 100 GB" appears. Mouse drags are fine: the first write's `hashchange` arrives after the next write, so the own-write token survives.
   - The keyboard fires input and change in one task. `onSliderInput` → `reflectHash("replace")` is upgraded to a push (`location.hash = …`). `onRangeChange` → `runFresh("replace")` reflects again before that `hashchange` is delivered, and the hashchange is then treated as external (`applyParams(…, "canonical")`).
   - **Same on `main`** (:4174 build), so not a P9 regression. Shot `shots/p9-acceptance/f6d-keyboard-end.png`.
   - Suspected: `frontend/src/lib/searchHash.ts` `sync.reflect`/`incoming`, together with `SearchPage.svelte` `onSliderInput`/`onRangeChange`.

## Harness (committed in `p9-harness/`; credentials only from env)

**New files**
- `seed_live.py`: media, users and library. Writes random passwords to `<dir>/creds.json`.
- `seed_agents.py`: Fleet A, tokens over the API, then `register_agent`, then activates alpha.
- `seed_copies.py`: share prefixes, the Archive duplicate and the Size test library.
- `login.mjs`: `FILEARR_PASSWORD=… node login.mjs <base> <user> <state.json>`.
- `f1-deeplinks.mjs`: `ADMIN_STATE`/`EDITOR_STATE`/`VIEWER_STATE`.
- `f2-agents.mjs`: `ADMIN_STATE`, `PGURL`.
- `f6-search.mjs`: `ADMIN_STATE`.
- `axe-loading.mjs`: F4 reproduction.
- `cls-trace.mjs`: per-route shift and API timeline.

**Changes to the existing scripts**
- `sweep.mjs`, `axe.mjs` and `cls.mjs` gained `STORAGE_STATE` (signed-in live runs) and `BROWSE` (a real library id instead of `browse/lib1/`).
- `sweep.mjs` gained the flow-3 shell checks (Menu link count; Paths, Theme and Sign out visible in the account menu).
- `axe.mjs` gained `AXE_RULES=all` (every default rule; nodes carry their rule) and records the page title, so a sign-in wall can't pass as clean.
- `cls.mjs` gained the `search?q=$SEARCH_Q` target (default `photo`) and records titles.

**Recipe**
1. Stack per `live-stack.md`, then `seed_live.py`, `seed_agents.py` and `seed_copies.py`.
2. `login.mjs` per user.
3. Run, for example:
   ```bash
   STORAGE_STATE=… BROWSE=browse/<id>/ node --experimental-strip-types sweep.mjs http://127.0.0.1:4173 out.json
   ```
   Use `AXE_RULES=all … axe.mjs <base> out.json <axe.min.js> <360|768|1280>` for axe, and `THEME=dark … cls.mjs` for CLS.

## NOT EXERCISED
- A real Go agent check-in (needs step-ca). Flow 2 used API-minted tokens consumed by `register_agent` and SQL for activation and `last_seen_at`.
- Search principal and tag type-ahead, and Reports Download, on live data (no ACL data, tags or report runs); mock-covered in Tasks 7/8.
- The whole-branch review, its fix wave and the `frontend-review-2.md` status line are the controller's.
