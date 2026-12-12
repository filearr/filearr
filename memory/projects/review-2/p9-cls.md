# P9 CLS budget — under 0.1 on every route, sub and width (Task 9)

- Date 2026-12-12. Base `3a083c6` (Task 8 head). Acceptance (ruling 11): cumulative layout shift ≤ 0.1 per route and sub at 360, 768 and 1280 px.
- **Before** = the Task 8 build (`3a083c6`), **after** = the follow-up commit `frontend: CLS floors only while loading`, both measured with the same harness and delay model.
- **Result: 129/129 measurements ≤ 0.1** (29 routes/subs × 3 widths cold load + 14 sub switches × 3 widths). Worst after: `#/admin/access` @768 **0.083**. Worst before: `#/jobs/queues` @360 **0.994**; 56/129 were over budget.
- Dark theme re-run on the final build: same result (0/129 over, worst 0.064; measured before the floors-only-while-loading follow-up), so no theme-dependent shifts; the tables below are light.

## How it is measured
- `memory/projects/review-2/p9-harness/cls.mjs` (Playwright Chromium, `serviceWorkers: "block"`). Each URL is cold-loaded in a **fresh context** at 360×740, 768×1024 and 1280×800, light theme (`THEME=dark` to repeat in dark).
- An init script registers `PerformanceObserver({type: "layout-shift", buffered: true})` before any page script and keeps every entry with its sources (node, previous → current rect).
- Entries with `hadRecentInput` are ignored. CLS = the largest **session window** (shifts < 1 s apart, window ≤ 5 s), the standard definition.
- Wait: `networkidle` (10 s cap) + 1.5 s.
- **Sub switches** (Admin, Jobs, Agents): load the first sub, settle, click the SubNav link of each other sub, settle again; only entries after the click count. Two numbers: standard CLS (input-adjacent shifts excluded, so a switch whose data lands within 500 ms scores 0) and **raw** (every shift counted). Both are reported; after the fixes raw is ≤ 0.1 too.
- Targets: every page and sub from `frontend/src/lib/routes.ts` (same list as `sweep.mjs`).

## Delay model (mock latency)
`mock.mjs` gains an opt-in `MOCK_DELAY=1` (default off, so the overflow and axe sweeps run as before). Path containment inside `dist` and the `127.0.0.1` binding are unchanged.
- API: `150 + FNV-1a("METHOD path-without-query") mod 251` ms, i.e. 150–400 ms, deterministic per endpoint, so the same page always gets the same arrival order and async sections land late, in a stable order.
- Static files other than `index.html`: `40 + FNV-1a(path) mod 81` ms (40–120 ms), so the page chunk lands after the shell has painted and the chunk fallback is actually seen.

## Run it
```
cd frontend && npm run build
cp -r dist <scratch>/dist && cp memory/projects/review-2/p9-harness/*.mjs <scratch>/
cd <scratch> && MOCK_DELAY=1 node mock.mjs dist 4720 &
node --experimental-strip-types cls.mjs http://127.0.0.1:4720 cls.json            # all routes, ~3 min
node --experimental-strip-types cls.mjs http://127.0.0.1:4720 cls.json admin,jobs/queues   # a subset
```
The console shows one line per measurement (`OVER` > 0.1); `cls.json` keeps, per measurement, the top shifts of the worst window with their sources (`y`/`h`, and `x`/`w` when they changed), which is what points at the culprit.

## Results (load, route × width)
| Route | 360 before | 360 after | 768 before | 768 after | 1280 before | 1280 after |
|---|---|---|---|---|---|---|
| `#/search` | 0.046 | 0.000 | 0.013 | 0.000 | 0.014 | 0.000 |
| `#/libraries` | **0.716** | 0.000 | **0.446** | 0.000 | **0.191** | 0.049 |
| `#/admin/users` | **0.789** | 0.000 | **0.213** | 0.037 | **0.148** | 0.027 |
| `#/admin/roles` | **0.351** | 0.000 | **0.135** | 0.005 | **0.140** | 0.009 |
| `#/admin/access` | **0.744** | 0.000 | **0.774** | 0.083 | **0.586** | 0.025 |
| `#/admin/keys` | **0.815** | 0.000 | **0.697** | 0.056 | **0.549** | 0.059 |
| `#/admin/auth` | **0.689** | 0.000 | **0.273** | 0.000 | **0.186** | 0.000 |
| `#/admin/sessions` | **0.547** | 0.051 | **0.189** | 0.017 | **0.174** | 0.018 |
| `#/admin/audit` | **0.405** | 0.021 | **0.126** | 0.004 | **0.145** | 0.008 |
| `#/admin/fields` | **0.839** | 0.000 | **0.626** | 0.054 | **0.462** | 0.020 |
| `#/admin/presets` | **0.411** | 0.000 | **0.133** | 0.002 | **0.130** | 0.005 |
| `#/jobs/queues` | **0.994** | 0.006 | **0.799** | 0.000 | **0.821** | 0.000 |
| `#/jobs/maintenance` | **0.241** | 0.006 | 0.088 | 0.000 | 0.083 | 0.000 |
| `#/jobs/backups` | **0.677** | 0.020 | **0.249** | 0.004 | **0.233** | 0.007 |
| `#/jobs/system` | **0.390** | 0.064 | **0.213** | 0.042 | **0.171** | 0.022 |
| `#/alerts` | 0.095 | 0.022 | 0.019 | 0.008 | 0.019 | 0.008 |
| `#/browse/lib1/` | 0.097 | 0.001 | 0.037 | 0.000 | 0.038 | 0.000 |
| `#/timeline` | **0.105** | 0.014 | 0.036 | 0.001 | 0.037 | 0.001 |
| `#/reports` | **0.194** | 0.000 | **0.130** | 0.044 | **0.159** | 0.014 |
| `#/agents/fleet` | **0.558** | 0.007 | **0.451** | 0.061 | **0.225** | 0.054 |
| `#/agents/enroll` | **0.744** | 0.000 | **0.630** | 0.001 | **0.369** | 0.002 |
| `#/agents/groups` | **0.579** | 0.000 | **0.159** | 0.002 | **0.126** | 0.002 |
| `#/agents/rollouts` | **0.126** | 0.000 | 0.051 | 0.001 | 0.050 | 0.001 |
| `#/taxonomy` | **0.126** | 0.000 | 0.026 | 0.000 | 0.018 | 0.000 |
| `#/filter-builder` | 0.055 | 0.000 | 0.041 | 0.000 | 0.027 | 0.000 |
| `#/help` | 0.081 | 0.000 | 0.046 | 0.000 | 0.059 | 0.000 |
| `#/about` | **0.118** | 0.000 | 0.058 | 0.000 | 0.070 | 0.000 |
| `#/account` | 0.081 | 0.000 | 0.046 | 0.000 | 0.058 | 0.000 |
| `#/kit` | 0.003 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |

Sub switches (click a SubNav link after the first sub has settled). Standard CLS / raw (input-adjacent shifts included):

| Switch | 360 before | 360 after | 768 before | 768 after | 1280 before | 1280 after |
|---|---|---|---|---|---|---|
| `admin/users→roles` | 0.000 / **0.162** | 0.000 / 0.000 | 0.000 / 0.047 | 0.000 / 0.005 | 0.000 / 0.057 | 0.000 / 0.009 |
| `admin/users→access` | 0.000 / 0.000 | 0.000 / 0.000 | 0.000 / **0.159** | 0.000 / 0.083 | 0.000 / **0.124** | 0.000 / 0.025 |
| `admin/users→keys` | 0.000 / 0.071 | 0.000 / 0.000 | 0.000 / 0.085 | 0.000 / 0.056 | 0.000 / 0.075 | 0.000 / 0.059 |
| `admin/users→auth` | 0.000 / 0.000 | 0.000 / 0.000 | 0.000 / 0.004 | 0.000 / 0.000 | 0.000 / 0.001 | 0.000 / 0.000 |
| `admin/users→sessions` | 0.000 / 0.051 | 0.000 / 0.051 | 0.000 / 0.037 | 0.000 / 0.017 | 0.000 / 0.028 | 0.000 / 0.018 |
| `admin/users→audit` | 0.000 / **0.104** | 0.000 / 0.021 | 0.000 / 0.043 | 0.000 / 0.004 | 0.000 / 0.028 | 0.000 / 0.008 |
| `admin/users→fields` | 0.000 / **0.128** | 0.000 / 0.000 | 0.000 / **0.146** | 0.000 / 0.054 | 0.000 / 0.031 | 0.000 / 0.020 |
| `admin/users→presets` | 0.000 / **0.130** | 0.000 / 0.000 | 0.000 / 0.034 | 0.000 / 0.002 | 0.000 / 0.039 | 0.000 / 0.005 |
| `jobs/queues→maintenance` | 0.000 / **0.163** | 0.000 / 0.000 | 0.000 / 0.078 | 0.000 / 0.000 | 0.000 / 0.084 | 0.000 / 0.000 |
| `jobs/queues→backups` | 0.000 / 0.087 | 0.000 / 0.014 | 0.000 / 0.064 | 0.000 / 0.004 | 0.000 / 0.086 | 0.000 / 0.007 |
| `jobs/queues→system` | 0.000 / **0.188** | 0.000 / 0.057 | 0.000 / **0.128** | 0.000 / 0.037 | 0.000 / **0.116** | 0.000 / 0.018 |
| `agents/fleet→enroll` | 0.000 / 0.000 | 0.000 / 0.000 | 0.000 / 0.018 | 0.000 / 0.000 | 0.000 / 0.001 | 0.000 / 0.000 |
| `agents/fleet→groups` | 0.000 / 0.000 | 0.000 / 0.000 | 0.000 / 0.027 | 0.000 / 0.000 | 0.000 / 0.017 | 0.000 / 0.000 |
| `agents/fleet→rollouts` | 0.000 / 0.000 | 0.000 / 0.000 | 0.000 / 0.030 | 0.000 / 0.000 | 0.000 / 0.018 | 0.000 / 0.000 |

## Causes and fixes (biggest first)
1. **Shell: footer pushed across the screen and `<main>` jumping 16 px** (every route; 0.3–0.8 alone on Admin/Agents/Jobs). The chunk fallback was one short line, so the footer sat mid-screen and was shoved off when the page arrived; a page's top `mt-4` collapsed through `<main>`, so `<main>` itself moved down 16 px when the page replaced the fallback. Fix (`App.svelte`): `<main>` is `flow-root` (no margin collapse) and `min-h-svh` (the footer starts below the fold); the fallback is a page-shaped skeleton (heading line, two text lines, a toolbar block, a content block) with a visually-hidden `role="status"` "Loading…".
2. **Jobs: first-load block above the SubNav** (`#/jobs/queues` 0.99/0.80/0.82). The "Loading job status…" StateBlock sat between the header and the SubNav, so its removal pulled the SubNav and the whole section up 86 px; the maintenance toggle appearing re-wrapped the header row. Fix (`JobsPage.svelte`): the block renders below the SubNav — on Queues in place of the summary content with `reserve="min-h-svh"`, on the other subs compact after their own content; an invisible, disabled stand-in holds the "Enter maintenance mode" button's place until the summary says whether it shows; the System chunk's loading block reserves its first height.
3. **Libraries** (0.72/0.45/0.19). The catalogue totals arriving re-wrapped the header row (+38 px) and the table growing from its loading row pushed "Add library", Recent scans and Failed jobs off screen. Fix: a `Skeleton` of the totals' width while they load; the table `reserve`s a screenful below lg and has a `lg:min-h-64` floor.
4. **Admin tables** (users 0.27 @360, fields, access, keys). Tables growing from the loading row pushed the forms/panels below. Fix: `reserve` on phones (cards are tall) and a floor on the table from md where one row is about the loading row's height (`UsersPanel`, `CustomFieldsPanel`, `RbacPanel` ×2, `LlmKeysPanel`, `ApiKeysPanel`, `ServiceAccountsPanel`).
5. **Reports** (0.19/0.13/0.16). Report list, custom reports, schedules and exports each grew or shrank in turn. Fix: `reserve` on the report list (two tiles), the custom-report list (one card; `lg:min-h-21` floor wrapper where a card is shorter than the loading block), and `reserve` + md/lg floors on the schedules and exports tables.
6. **Agents** groups (0.58 @360) and enroll (0.11 @768). Fix: groups table `reserve` + md/lg floor; on Enroll a chip-shaped `Skeleton` instead of the "No groups beyond Global" sentence while the groups load (the sentence re-wrapped the mint row when replaced by chips) and a md floor on the tokens table.

Why a "floor" (`min-h` on the DataTable root while it loads): a shift's score is impact area × the largest distance any node moved in that frame. When a table's rows arrive, its column widths re-flow, so header cells jump sideways by 100–150 px; any vertical move in the same frame, even 4 px, then multiplies a large impact area by that distance. The floors apply **only while the section's data is loading** (follow-up commit): once the rows are in, the table sizes to its content, so a small or empty list leaves no gap. The one exception is `RbacPanel` at lg (`lg:min-h-20` on Groups and Path grants, kept after load): one row there is ~4 px shorter than the loading row, and dropping that floor measured 0.118 on `#/admin/access` @1280; its slack is under 5 px. Custom fields moved from a floor to a loading-only `reserve` (`md:min-h-[4.5rem]`), since dropping its md floor measured 0.120 @768.

## Kit
- `Skeleton` (`lib/ui/Skeleton.svelte`, exported): `variant="block"` (sized by classes) or `variant="lines"` (`lines`, last one `w-2/3`); `bg-surface-3`, `animate-pulse` (stilled by the reduced-motion rule), `aria-hidden="true"`.
- `StateBlock` `reserve`: loading state only; a px number (inline `min-height`) or Tailwind `min-h-*` classes written literally (other tokens are dropped). `DataTable` passes `reserve` to its loading block.
- Helpers in `lib/ui/skeleton.ts` (`reserveAttrs`, `skeletonLineWidths`), Node-tested in `tests/skeleton.node.test.ts`.

## Carry-over (Admin)
Each Admin section opened with a double gap: section `mt-6`, heading, then the first panel's own `mt-6`/`mt-8`. The section now sets `[&>h2+section]:mt-4`, so the panel directly under the heading takes the `mt-4` the Jobs and Agents sections use; panels that follow another panel keep their own margin.

## Other sweeps on the final build
- Overflow sweep (`sweep.mjs`, 360 px, light + dark): **58/58 pass**, 0 page errors.
- Axe colour-contrast (`axe.mjs`, axe-core 4.10.2): **0 violations** at 360 and at 1280 (58/58 pass each).
