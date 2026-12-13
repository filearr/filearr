# P10 delivery acceptance — review-focus 1–8 on the live stack (Task 9)

- Date 2026-12-13. Branch head `ed575ad` (Tasks 1–8). Nothing in product code was changed.
- **Tally: 5/8 review-focus items PASS** (1, 2, 4, 5, 6). **FAIL: 3** (a tab left open across a deploy cannot open a page it never visited, and auto-reloads once before any click), **7** (a list→grid switch briefly puts 7–8 thumbnails in flight), **8** (axe: 2 `scrollable-region-focusable` nodes on Admin → Audit at 1280, data-dependent). Focus 2 passes for the app (70/70), but the bundled manual `/docs/` has 3 CSP violations (F2a).
- Suites at head: backend **3947 passed** (`uv run pytest -q`, PG 16, 8 min 50 s), `ruff check filearr tests` clean; frontend `check` 0/0 (760 files), `check:tests` clean, `npm test` **1342/1342**, `build` ok; agent `go vet ./...` clean, `go test ./...` **27/27 packages ok**.

## Stack (all on 127.0.0.1, all stopped at the end)

Run artifacts (JSON, logs, screenshots; file names in this note are relative to it): `/tmp/claude-0/s/357950853860/scratchpad/t9/p10/` (scratch, may be cleared).

| Component | How |
|---|---|
| PostgreSQL 16 | The P9 Task 11 cluster (`/var/tmp/t11pg/data`, `postgres` OS user, :5433) with its seed. The same server hosted the pytest databases. |
| Meilisearch v1.53.1 | P9's mirror.gcr.io rootfs via `ld-musl-x86_64.so.1`, :7700, on P9's `db` dir. |
| API + worker | **Production path**: uvicorn `filearr.main:app` on **:8484**, cwd = a scratch `app/` holding `static/` (= `frontend/dist` from `FILEARR_VERSION=1.2.3 npm run build`, as the Dockerfile's `COPY --from=frontend /build/dist ./static`) and `docs-site-html/` (`mkdocs build --strict` with mkdocs-material, as the Dockerfile's docs stage). Env as `live-stack.md` plus `FILEARR_VERSION=1.2.3`. Auth on, agents on, semantic off. The backend's StaticFiles serves the SPA, so every header comes from `filearr/headers.py`. No `vite preview` anywhere. |
| Caddy v2.11.4 | The stock binary from the `caddy:2.11.4` image (mirror.gcr.io layers, pulled for Task 2). It has no `layer4`/`cloudflare` modules, so two local variants were run (committed in `p10-harness/`): `Caddyfile.internal.local` = the committed `Caddyfile.internal` with only `admin 127.0.0.1:2019`, `skip_install_trust` and `:443` → `127.0.0.1:8443` changed; `Caddyfile.acme.local` = the acme file's `filearr.<domain>` handle (HSTS + encode + reverse_proxy) and unknown-host 404, with `tls internal` on `*.filearr.test:9443` standing in for the DNS-01 wildcard. Upstream `127.0.0.1:8484`, h1/h2. |

Extra seed (live, in addition to P9's): a **Thumbs** library of 80 generated 1600×1200 JPEGs (scanned, extracted, thumbnailed); two `largest_files` CSV exports, one grown to **83,886,369 bytes** on disk (rows repeated, `file_size_bytes` updated) and one with its artifact deleted (→ 410).

**Caddy trust-store incident (fixed):** the first Caddy run had no `skip_install_trust`, and Caddy installed its local root CA into the system store (`/usr/local/share/ca-certificates`), NSS and the Java keystore. It was removed with `caddy untrust --cert <data>/pki/authorities/local/root.crt`. The store listings were checked afterwards: only the original three CAs are left. Both committed variants now set `skip_install_trust`.

## Flow table

| # | Review focus | Result | Evidence |
|---|---|---|---|
| 1 | Headers direct and through Caddy, HSTS only on TLS | **PASS** | `f1-headers.sh`, 13 paths × 3 front ends; full sets in `p10-harness/headers/`. **Direct :8484 (HTTP/1.1)**: `/`, `/index.html`, `/sw.js`, `/theme-boot.js`, `/manifest.webmanifest`, `/icon-512.png` and `/docs/` are `no-cache`; `/assets/AboutPage-DRXarW_-.js` and `/workbox-835c8c05.js` are `public, max-age=31536000, immutable`; `/swagger-ui/swagger-ui.css` is `public, max-age=86400`; `/api/v1/version` and `/api/docs` have no Cache-Control (API unchanged, ruling 2); the non-route `/search` is a 404 with `no-cache`. All 13 carry nosniff, `strict-origin-when-cross-origin`, `DENY`, the Permissions-Policy, COOP `same-origin` and the CSP. `/api/docs` has its own CSP (`script-src 'self'` + 2 hashes), `/docs/` has its own (6 hashes + Google Fonts). **Caddy internal (:8443, h2)**: identical sets, **0 HSTS**, each header exactly once per response (13/13), `via: 1.1 Caddy`. **Caddy acme-variant (:9443, h2)**: identical sets plus `strict-transport-security: max-age=31536000` on all 13, once each; the unknown-host 404 has no HSTS (`headers/unknown-host.txt`). Note: a **HEAD** on `/api/v1/version` or `/api/docs` returns 404 (GET-only routes fall through to the SPA mount; `headers/direct-head.txt`), so the matrix uses GET. Pre-existing, and harmless for the ruling. |
| 2 | 0 CSP violations on every route/sub × theme; map tiles; report-only switch | **PASS** (app 70/70) + F2a | `f2-csp.mjs` at 1280, a real SW (not blocked), console "Refused to…/Content Security Policy" messages **and** an init-script `securitypolicyviolation` listener. 29 route/sub targets (routes.ts) + search results, grid (8 thumbs loaded), item detail, map with tiles on (real and stubbed) and `/api/docs`, × light/dark: **0 console, 0 events, 0 page errors on all 70 app states**, `html.dark` on every dark one. **Map**: tiles on (`mapTiles=on`): 4 tile requests to `tile.openstreetmap.org`, 12 SVG `<image>` tiles. Real egress fails with `net::ERR_TUNNEL_CONNECTION_FAILED` (the sandbox proxy refuses the host), not CSP. With tiles answered by a stub PNG through `page.route`, 4/4 tile responses were 200 and there were 0 violations (`img-src https:` admits them). Screenshots `f2-map-*.png`. **`FILEARR_CSP_MODE`**: `report-only` makes the header `content-security-policy-report-only` on `/`, `/api/v1/version`, `/api/docs` and `/docs/`; `off` removes it; `enforce` restores it (`headers/csp-mode.txt`). **F2a:** `/docs/` (the manual) has 3 violations in both themes; see Failures. |
| 3 | Update toast; nothing reloads until clicked; missing chunk → exactly one reload | **FAIL** (F3a); the core flow passes | `f3-sw.mjs`, real SW. **Core: PASS.** Build A (1.2.3, entry `index-CxiPaWOI.js`) installs and controls. Libraries and Jobs were visited first. `static/` was swapped for build B (1.2.4, `index-Bb4EzY2J.js`) and `registration.update()` was called. The toast "A new version of Filearr is available · Reload" appeared **40 ms** later, with B `waiting`. Over 15 s with hash navigation to Libraries and Jobs → Queues (both visited before): **0 loads**, the window marker survived, the entry was still A, and the toast stayed. Clicking the toast's Reload gave exactly 1 load; the entry is now `index-Bb4EzY2J.js`, which contains "1.2.4". **preloadError: PASS.** `TaxonomyPage-*.js` was deleted and `#/taxonomy` opened: 1 reload (2 × 404 from the SW for the chunk, mark written), then the StateBlock "This page failed to load — Filearr may have been updated since this tab was opened. Reload". Still 1 reload 13 s later. **Stale tab: FAIL (F3a).** In a fresh tab, after a deploy, a page whose chunk the tab never fetched gives **1 automatic reload before any click**, and then the same StateBlock. The page's own Reload reloads into the same broken page. Only the toast's Reload recovers. |
| 4 | Footer + About show the release version; dark first frame | **PASS** | `f4-identity.mjs`. Image-equivalent run (build and backend both with `FILEARR_VERSION=1.2.3`): `/version` `app_version` is "1.2.3"; the footer reads "Filearr 1.2.3· build ed575ad · …"; About shows 1.2.3. **First paint:** the entry chunk is held (never answered), so the app cannot mount, and a first-rAF probe plus a screenshot capture what theme-boot.js and the CSS paint. All 5 combinations pass with `#app` empty. OS dark + pref dark, OS dark + pref system and OS light + pref dark give `html.dark`, `color-scheme: dark`, both theme-color metas `#020617`, and screenshot pixels rgb(2,6,23). OS dark + pref light and OS light + pref system give light, `#ffffff`, rgb(255,255,255). Shots `f4-firstpaint-os*-pref*.png`. |
| 5 | Render throw → boundary, nav, Try again, About Markdown without query | **PASS** | `f5-boundary.mjs`. A real data path: `/api/v1/stats/timeline` answered `{"invalid_count":0}` (no `buckets`), so Timeline's `$derived` throws during render. On `#/timeline?probe=PROBE_SECRET_7731`: the boundary StateBlock "Something went wrong on this page." with Try again and Reload. Nav to Search works (boundary gone), and back to Timeline the boundary shows again. With the route released, **Try again** renders the Timeline. About → Copy as Markdown has "## Recent client errors": `render · /#/timeline · ×2`, `TypeError: Cannot read properties of undefined (reading 'length')` and 5 stack lines. **No `?` query and no probe marker** anywhere in the Markdown. 0 page errors. |
| 6 | Large export streams (no Blob, flat heap); failing export inline | **PASS** | `f6-downloads.mjs`, Reports → Exports. The 83,886,369-byte export: `HEAD …/download` 200, then a browser download event (`filearr-export-62ac….csv`), saved **83,886,369 bytes in 409 ms**. The server log shows HEAD 200 then GET 200. **`URL.createObjectURL` calls: 0.** CDP `Runtime.getHeapUsage`: before 3,493 KiB, peak during 3,888 KiB, after 3,661 KiB, so the heap moves by under 0.5% of the file. The page stays on `#/reports`. **Failing export** (artifact deleted): HEAD 410, then the GET re-ask for the detail is 410. The inline Alert reads "Largest files: export artifact missing", and no download starts. Shot `f6-fail-inline.png`. |
| 7 | HTTP/1.1 grid: ≤ 4 thumbnails in flight, API not starved | **FAIL** (F7a, transient); API not starved | `f7-thumbs.mjs`, CDP protocol `http/1.1`, `q=tile`, 1600×2400 viewport plus a scroll. **Warm cache, list→Grid**: 80 tiles, 80 requests, **max in flight 4**, API `/version` 4–9 ms during load (baseline 3–5). **Cold cache** (thumbnails dir moved aside, so each tile is rendered inline), **deep-linked `&view=grid`**: 36 tiles, **max 4**, API 12–50 ms. **Cold cache, list→Grid switch**: max in flight **7** (78 requests) and **8** (77) in two runs, API up to 96 ms. Log `f7/cold2.json`: 4 list-row thumbs start at t=0, 3 grid thumbs start at t=50 ms while those 4 are still downloading, and in-flight is back to ≤ 4 by ~230 ms. API calls were never starved (max 96 ms). |
| 8 | P9 sweeps: overflow 58/58, axe 0, CLS ≤ 0.1 | **FAIL** (F8a, axe at 1280 only) | P9 harness against :8484 (backend-served, enforcing CSP). **Overflow** `sweep.mjs` at 360: **58/58**, with the shell checks (9 Menu links; Paths, Theme, Sign out) passing on all 58. **axe** `AXE_RULES=all`: **360: 58/58 with 0 nodes; 768: 58/58 with 0 nodes; 1280: 56/58**. The 2 failures are Admin → Audit, light and dark: `scrollable-region-focusable` on the DataTable's `lg` scroll box. **CLS** `cls.mjs`, light and dark × 360/768/1280: **132/132 ≤ 0.1** per theme, worst admin/keys 0.081 (360). `search?q=photo` 0.000 at all widths. **Admin → Custom fields (the 0.138/0.125 the mock showed): live 0.001 / 0.061 / 0.018 (360/768/1280), the same in both themes.** reports 0.000, jobs/system ≤ 0.025, agents/fleet ≤ 0.070. All sub switches 0.000. |

## Failures (for the fix wave)

1. **F3a: a tab open across a deploy cannot open a page it never visited** (focus 3).
   - Steps:
     1. Open the app on build A with the SW active, without visiting Timeline.
     2. Deploy build B (swap `static/`). The update check offers the toast, and B is `waiting`.
     3. Click Timeline in the nav.
   - Expected: nothing reloads until the toast is clicked, and the page loads or says why without looping.
   - Actual:
     - `TimelinePage-<A>.js` is gone from the server and is not in the runtime cache. The preload guard reloads **automatically, once**.
     - The **old SW is still active**, so it serves the precached **old** `index.html`, which references the same missing chunk. The StateBlock "This page failed to load — Filearr may have been updated…" shows.
     - Its **Reload** button (`location.reload()`) reloads into the same old shell: 1 more load, same block.
     - Only the toast's Reload (`updateSW(true)` → skipWaiting) recovers, and lands on the new entry.
   - Evidence: `f3/run.log` ("stale-unvisited", "stale-inpage-reload", "stale-toast-reload"). Shots `f3/f3-stale-unvisited.png`, `f3/f3-stale-inpage-reload.png`, `f3/f3-stale-toast-reload.png`.
   - Cause: rulings 6 and 7 interact. The shell-only precache makes unvisited lazy chunks network-only, and every `location.reload()` stays under the old SW while the new one waits.
   - Suspected files:
     - `frontend/src/App.svelte:603-611` (`pageLoadFailed` Reload calls `location.reload()`).
     - `frontend/src/main.ts:24-26` (the guard's `reload: () => location.reload()`).
     - `frontend/src/lib/swUpdate.svelte.ts` (`activate()` already does the right thing: activate the waiting SW, else reload).
   - A fix would route both reloads through "activate the waiting SW if there is one". Whether the guard's automatic reload should also activate it, or wait for the toast, is a ruling question.
2. **F7a: thumbnails briefly exceed 4 in flight after a list→grid switch** (focus 7).
   - Steps: cold thumbnail cache, `#/search?q=tile` in list view, then click Grid at once.
   - Expected: ≤ 4 thumbnail requests in flight.
   - Actual: 7–8 for ~0.25 s.
   - Cause: the list rows' Thumbs are destroyed and release their slots (ruling 14: "a removed tile releases its slot"), but Chromium does not cancel the removed `<img>` requests, so they keep their sockets while 3–4 grid tiles take the freed slots.
   - Impact: small. API calls peaked at 96 ms against 3–5 ms baseline, so no starvation. Deep-linked grid and warm cache stay at ≤ 4.
   - Evidence: `f7/cold.json`, `f7/cold2.json` (`log`).
   - Suspected: `frontend/src/lib/thumbQueue.ts` / `frontend/src/lib/Thumb.svelte` release on destroy. Options:
     - clear `img.src` before release, which does cancel in Chromium;
     - or hold the slot until the removed image's load/error fires.
3. **F8a: Admin → Audit at 1280, `scrollable-region-focusable`** (focus 8, light and dark).
   - Element: `div.hidden.overflow-x-auto.rounded-control.border.border-border.lg:block` (the DataTable table wrapper). `scrollWidth` 1242 > `clientWidth` 1214, with 0 focusable descendants.
   - Cause: live data. The `report_export_downloaded` audit row's Details is one 173-character JSON token with no spaces, which sets the column's min-content (714 px) and widens the table.
   - Data dependence: this row exists because focus 6 ran first. P9 had no such row and scored 0.
   - Suspected files:
     - `frontend/src/lib/AuditPanel.svelte:97-98` (`detailsCell` span: needs `break-all`/`[overflow-wrap:anywhere]`);
     - and, kit-wide, `frontend/src/lib/ui/DataTable.svelte:189` (a scroll wrapper with no `tabindex`/label; P9's About fix solved the same rule locally).
   - Evidence: `f8/axe-1280.log`, `f8/audit-1280.png`.
4. **F2a: `/docs/` manual under its CSP** (outside the app routes, both themes). 3 violations on `/docs/` and `/docs/agents/`:
   - `connect-src` blocks `https://api.github.com/repos/filearr/filearr` and `…/releases/latest` (mkdocs-material's repo widget);
   - `script-src-elem` blocks `https://unpkg.com/mermaid@11/dist/mermaid.min.js`, so **mermaid diagrams render as raw "flowchart TB" source**.

   Offline deployments never had either. Online ones lose the diagrams to P10. Evidence: `docs-mermaid.mjs`, shot `f2-docs-mermaid.png`. Suspected: `backend/filearr/headers.py` docs-site policy, or `mkdocs.yml` (vendor mermaid into the site, or drop `repo_url` stats). A ruling is needed: vendor, or allow it.

## Harness (`memory/projects/review-2/p10-harness/`; credentials only from env)

- `lib.mjs`: route/sub targets from routes.ts; `login(ctx, base, user)` per context (`FILEARR_PASSWORD` / `FILEARR_PASSWORD_<USER>`); the `securitypolicyviolation` collector.
- `f1-headers.sh <static> <base> [curl opts]`, `Caddyfile.internal.local`, `Caddyfile.acme.local`, `headers/*.txt` (captured sets).
- `f2-csp.mjs` (`BROWSE`, `SEARCH_Q`, `ONLY`) and `docs-mermaid.mjs`.
- `f3-sw.mjs`: `SWAP_CMD`, `DELETE_CMD` and `SWAP2_CMD` are shell commands that do the static-dir swaps, so the script holds no paths.
- `f4-identity.mjs` (`EXPECT_VERSION`), `f5-boundary.mjs`, `f6-downloads.mjs` (`BIG_ROW`/`FAIL_ROW`), `f7-thumbs.mjs` (`SEARCH_Q`, `DIRECT_GRID`).
- **Changed P9 script:** `p9-harness/axe.mjs` injected axe with `addScriptTag`. That is an inline `<script>`, which the enforcing CSP now blocks. It now evaluates the axe source through the protocol, so pages keep their real CSP during scans. Path containment and binding are unaffected; the mock was not touched.
- **Recipe:**
  1. Start PG, Meili and the worker per `live-stack.md`.
  2. `FILEARR_VERSION=1.2.3 npm run build`, then copy `frontend/dist` to `<app>/static` and run `mkdocs build` into `<app>/docs-site-html`.
  3. From `<app>`, start `uvicorn filearr.main:app --host 127.0.0.1 --port 8484` with `PYTHONPATH=backend`.
  4. Run the scripts with `node --experimental-strip-types` (needed for f2's routes.ts import).
  5. For the P9 sweeps, use `login.mjs` → `STORAGE_STATE`, against `http://127.0.0.1:8484`.

## NOT EXERCISED / caveats
- The real acme path (DNS-01, the layer4 CA passthrough, agents mTLS). The stock Caddy lacks those modules, and the local variant tests the HSTS handle only.
- Real OSM tile pixels. There is no egress. The tile requests were made and were not CSP-blocked, and stubbed tiles loaded.
- A real docker image build. The image was reproduced by the Dockerfile's steps: the env var at build and at run, `static/` and `docs-site-html/`.
- The whole-branch review, the fix wave and the `frontend-review-2.md` status line belong to the controller.

## After fix wave (2026-12-13)

- Fix commits on top of `3fca54c`: `0a3832a` (C1), `7b1eb91` (I1), `180d1a1` (I2), `3db54ef` + `0fb301c` (I3). The results above are kept as they were.
- **Tally: F3a, F7a, F8a and F2a all PASS now; the regression sweeps still pass.**
- **Stack:** the same as above, all on 127.0.0.1, all stopped at the end: PG 16 `/var/tmp/t11pg`, Meilisearch v1.53.1, worker, and uvicorn on :8484 serving the built SPA and the built manual from a scratch `app/`.
  - Build A is `FILEARR_VERSION=1.2.3`, entry `index-D3bLTNZa.js`. Build B is 1.2.4, entry `index-BE6QPEao.js`. Both come from fix-wave head.
  - The manual was built with `scripts/docs_mermaid.py fetch`, then `mkdocs build --strict` (mkdocs-material 9.8.2), then `docs_mermaid.py check site`.
  - Caddy was not re-run: no header or Caddy change touches it.
  - Run artifacts: `/tmp/claude-0/s/357950853860/scratchpad/fw/` (scratch).

| Item | Result | Evidence |
|---|---|---|
| F3a (C1) | **PASS** | New `p10-harness/f3-recover.mjs`. In each case: real SW, tab on A, deploy B, toast shown and B `waiting`. **S1 guard:** a never-visited `#/timeline` gives **1 load** (the guard's automatic reload, which now activates B), lands on `index-BE6QPEao.js` (1.2.4), and Timeline renders. No waiting SW is left, and there are 0 further loads over 10 s. **S2 in-page Reload:** the guard's 60 s mark was preset, so the guard declines and "This page failed to load … Reload" shows with 0 loads. One click gives **1 load**, lands on B, and Timeline renders; 0 more loads in 10 s. **S3 tab opened after the deploy:** tab 2 opened on **1.2.3** under the old SW with B `waiting`, which is the review's case. A never-visited `#/taxonomy` gives **1 load** onto 1.2.4 and Taxonomy renders; 0 more in 10 s. Tab 1, which was offered the update, reloaded once onto 1.2.4 (the accepted cross-tab cost). **S4 boundary Reload:** a Timeline render throw (bad data) shows "Something went wrong … Try again / Reload". One click gives **1 load** onto B; 0 more in 10 s. **Original `f3-sw.mjs` re-run:** the toast appeared in 45 ms. 0 loads in 15 s with navigation, and the toast stayed. Toast Reload gives 1 load onto B. preloadError on a deleted chunk with no waiting SW: **1 reload**, then the StateBlock, still 1 after 13 s (no loop). The stale-unvisited step now recovers: 1 automatic reload onto the new entry, and the page renders. |
| F7a (I1) | **PASS** | `f7-thumbs.mjs`, HTTP/1.1. **Cold list→Grid ×5: max in flight 4 every run** (76–84 requests, 76–80/80 tiles loaded). In 4 of the 5 runs, the 4 list thumbnails end as `net::ERR_ABORTED` when the grid replaces them, which shows the src-clear cancels them. API `/version` during load ran 4–49 ms. Exception: one 602 ms sample in run 1, the first inline thumbnail renders after the server started. In-flight was 4 at that point, so 2 sockets were free: this is server-side warm-up, not socket starvation. It did not recur in runs 2–5, where the maximum was 39 ms. **Warm list→Grid: max 4** (80/80). **Cold deep-linked grid: max 4** (36/36). The thumbnails dir was restored afterwards. |
| F8a (I2) | **PASS** | A fresh `report_export_downloaded` row (184-character JSON) was created by a GET export download before each run. **axe `AXE_RULES=all` admin/audit: 0 nodes at 360/768/1280 × light/dark.** At 1280 the table region `Security events table` has `scrollWidth` 1214 = `clientWidth` 1214 (it was 1242 > 1214), and the JSON wraps to 3 lines (`f8/audit-1280.png`). Below `lg` the region is `display:none`, so it is not a tab stop. **Full axe sweep: 58/58 with 0 nodes at 360, 768 and 1280.** DataTable callers: on 20 routes, 68 tables were each checked at 1280 and 768 to be a `region` named "<caption> table" with tabindex 0, border and rounding intact. Three visible tables still scroll sideways by design and are now keyboard-scrollable: Filter builder "Live results" at 1280 and 768, and Agents → Groups at 768. |
| F2a (I3) | **PASS** | New `p10-harness/docs-csp.mjs`. **All 20 manual pages × light/dark, plus instant navigation from setup to agents: 0 CSP violations** (events and console), 0 page errors. **Mermaid:** global `mermaid` is the vendored 11.17.2. Both diagram pages (`/docs/`, `/docs/agents/`) render an **SVG** inside material's closed shadow root, counted through an `attachShadow` spy. This holds after instant navigation too, and no raw source shows. **No request to unpkg or jsdelivr.** **GitHub widget:** egress worked this time. `api.github.com/repos/filearr/filearr` returned 200 and the widget shows its facts. `…/releases/latest` returned 404 from GitHub itself because the repo has no release; that is not CSP, and the widget handles it. Response header: `connect-src 'self' https://api.github.com` on `/docs/` only. |
| Regression | **PASS** | `f2-csp.mjs`: **72/72 states with 0 console CSP messages and 0 events**. The real OSM tile egress is still refused by the sandbox proxy (403), which is not CSP. **Overflow** `sweep.mjs` at 360: **58/58** with shell checks. **CLS** light and dark × 360/768/1280: **132/132 ≤ 0.1 per theme**, worst admin/keys 0.081. `search?q=photo` scores 0.000 at every width. |

- **Gates at fix-wave head:**
  - frontend: `check` 0/0 (761 files), `check:tests` clean, `npm test` **1360/1360**, `build` ok.
  - backend: `test_headers_p10.py`, `test_docs_mermaid.py` and `test_docs_serving.py` give **100 passed**; `ruff check filearr tests` is clean, and `scripts/docs_mermaid.py` passes ruff check and format.
  - docs: `mkdocs build --strict` ok, and `docs_mermaid.py check` ok.
- **Entry chunk:** 50,313 B (18,117 gzip), up from 49,122 (17,649) at `3fca54c`. That is +2.4% (+2.7% gzip) on top of the accepted +7.0% versus main. It is the shared recover helper, which the ruling puts in the entry chunk.
- **NOT EXERCISED:** a real `docker build` of the new docs stage (its commands were run by hand, in the same order) and the Pages workflow run. Caddy was not re-run.
