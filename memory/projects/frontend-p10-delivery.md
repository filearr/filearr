# Frontend P10 — Performance, PWA, delivery (implementation plan)

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Date:** 2026-12-12 · **Rulings:** owner-accepted 2026-12-13 (all fifteen as proposed) · **Spec:** `memory/projects/frontend-review-2.md` §"P10 — Performance, PWA, delivery" + the **P10 checklist** and **Parked/backlog** in its P9 status line · findings D3/D4/D5/D7/D17/D18/D19/D24 in `review-2/D-cross-cutting.md`.
**Branch:** `claude/zealous-hypatia-yq43ut` (session-designated), off `main` 8e6e9bc.
**Goal:** A deploy is picked up predictably: the shell is never stale, hashed assets are cached forever, a new version is offered rather than forced, and a missing chunk recovers. Responses carry security headers, including an enforcing CSP that the app passes on every route. The release image says which version it is. The first paint is in the right theme. A render error shows a recoverable message and lands in About's diagnostics. Large downloads stream to disk. Polling and thumbnails stay off the API's critical path. P9's parked items are closed.

## Audit (2026-12-12, `main` 8e6e9bc)
Two read-only audits. Line numbers are from that audit; re-check them before editing.
- **Already done (spec is stale):**
  - D19 dev gallery: production emits only `KitUnavailable`.
  - L1 thumbnail policy: `thumbPolicy.thumbable`, one video retry, `loading="lazy" decoding="async"`, thumb endpoint `immutable` + ETag.
  - D18: the `?api_key=` path is gone.
  - Every `usePolling` site already pauses when the tab is hidden.
  - `cleanupOutdatedCaches()` is already in the generated `sw.js`.
- **HTTP caching:** the backend serves the SPA via `StaticFiles(html=True)` (`main.py:193`), with ETag/Last-Modified and **no Cache-Control** on `index.html`, `/assets`, `sw.js`, `registerSW.js`, the manifest, `/swagger-ui` and `/docs`. Caddy (`Caddyfile.internal`, `Caddyfile.acme`) sets no response headers. Plain `:8484` bypasses Caddy.
- **Security headers:** none anywhere.
  - D7 sketch: `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'`.
  - No inline scripts in the built `index.html`, and no `{@html}`.
  - About 20 inline `style` attributes, so `style-src 'unsafe-inline'` is required.
  - `/api/docs` (FastAPI Swagger HTML) has an inline init script.
  - Map tiles default to `tile.openstreetmap.org`, and users can override the tile URL in localStorage.
  - No browser-side Meilisearch calls.
- **PWA:**
  - `registerType:"autoUpdate"` with a bare `registerSW.js`, which skips waiting and claims clients: a deploy swaps code under an open form.
  - No update prompt and no `vite:preloadError` handler.
  - The precache is 63 entries / 1,278 KiB, including the rarely used Agents (152 kB), Admin (128 kB), GroupDialog and basemapData chunks.
  - No runtime caching.
  - The manifest `theme_color` is a static `#0f172a`. The maskable icon is the same file as `icon-512.png`, with no safe zone.
- **Identity:**
  - The Dockerfile frontend stage uses `npm install` with an optional lockfile (D3).
  - `__APP_VERSION__ = FILEARR_VERSION ?? "dev"`, but nothing sets it, so release images say "Filearr dev" (D4).
  - Backend `__version__ = "0.1.0"` is hard-coded. The footer ignores the runtime `app_version`.
- **Theme flash (D24):** `index.html` has no pre-paint theme script, `theme-color` is a static `#ffffff`, and there is no `color-scheme` meta. The theme is applied by `renderTheme()` after mount.
- **Errors (D17):** no `<svelte:boundary>`, no `error`/`unhandledrejection` listeners, and `main.ts` only mounts. A render throw leaves a blank page. About's Markdown export has no error log.
- **Downloads:** exports, reports, custom reports and backups go through `saveBlob` (`api.ts:2343`): the whole file in memory, then an object URL. Retrieve already streams (anchor + 1-byte Range probe).
- **Polling:**
  - Jobs polls `/jobs/summary` every 4 s on every sub (~15 requests/min, ~30 on Queues).
  - Agents polls every 15 s.
  - Libraries polls every 30 s (`/libraries` + `/scans?…limit=500`).
  - Exports polls every 4 s while any export runs, otherwise every 60 s.
  - No backoff on errors and no jitter.
- **Thumbnails:** no client concurrency cap. Over HTTP/1.1 (`:8484`) a results page of tiles can take all 6 sockets and stall API calls (the P7 SSE lesson). Cache misses are generated inline on first view.
- **P9 parked, all still open:**
  - Agents held on its error block while one part fails, with a full fan-out on every poll (`agentsFleet.runKind`, `AgentsController.svelte.ts:305`).
  - Search `pageReady` waits on the slowest vocabulary (`SearchPage.svelte:1677`).
  - `opacity-60` loading dims in Timeline :169, LibraryDiagnoseModal :103 and FolderTreemap :257.
  - Fleet sort lost after a SubNav round trip.
  - Palette test misses `ring-offset-*` and arbitrary `[#hex]` colours.
  - `min-h` floors kept after a failed first load (ApiKeys, LlmKeys, Libraries, Exports).
  - SearchPage is 2,508 lines.
- **Dead code** (P8 said remove in P10): `semanticStats()`, `invalidateProfiles()`, `list/create/update/deleteAgentShareMap` and their types. All have no callers.

## Rulings (orchestrator; owner-accepted 2026-12-13)
1. **Backend owns the baseline headers.** One pure-ASGI middleware (same pattern as `SessionCookieMiddleware`) sets cache and security headers on every response, because `:8484` bypasses Caddy. Caddy adds only HSTS on its TLS sites and duplicates nothing else.
2. **Cache-Control:**
   - `/assets/*` and root `workbox-*.js` (content-hashed): `public, max-age=31536000, immutable`.
   - `index.html`, SPA fallbacks, `sw.js`, `registerSW.js`, `manifest.webmanifest`, root icons and `/docs` HTML: `no-cache`.
   - `/swagger-ui/*` (unhashed): `public, max-age=86400`.
   - API responses: unchanged. The thumbnail endpoint keeps its own header.
3. **Security headers on every response:**
   - `X-Content-Type-Options: nosniff`
   - `Referrer-Policy: strict-origin-when-cross-origin`
   - `X-Frame-Options: DENY`
   - `Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=(), usb=()`
   - `Cross-Origin-Opener-Policy: same-origin`
4. **CSP, enforcing by default:**
   - Policy: `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; connect-src 'self'; worker-src 'self'; manifest-src 'self'; font-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'`.
   - `img-src https:` admits user-chosen map tile hosts, so images are the one relaxed directive.
   - `/api/docs` gets its own policy, allowing only its inline init script by hash (computed at startup from the HTML FastAPI renders).
   - `FILEARR_CSP_MODE=enforce|report-only|off` (default `enforce`) is the escape hatch for self-hosters, and is documented.
   - Acceptance: 0 CSP violations in the browser console on every route and sub, in both themes.
5. **SW updates are offered, not forced.** `registerType:"prompt"` via `virtual:pwa-register`. On `needRefresh`, a persistent kit toast "A new version of Filearr is available" with a **Reload** action, which runs `updateSW(true)`. No `skipWaiting` until the user accepts.
6. **Missing chunk recovers.** `vite:preloadError` triggers one automatic reload per session (guarded by a `safeStorage` flag with a timestamp). A second failure within 60 s shows the existing "reload Filearr" StateBlock instead of looping.
7. **Precache trims:**
   - Precache only the shell (index.html, the entry chunk and its static imports, the CSS, icons and manifest).
   - Every other `/assets/*.js` is cached on first use by a `CacheFirst` runtime route (max 200 entries, 30 days). Hashed names make that safe.
   - No SW cache for thumbnails: the HTTP `immutable` header already covers them.
   - Target: precache ≤ 400 KiB.
8. **Version identity:**
   - The Dockerfile frontend stage uses `npm ci` and requires the lockfile.
   - `ARG FILEARR_VERSION`, passed by `build.yml`, goes to both the frontend build and an image `ENV FILEARR_VERSION`.
   - The backend `app_version` reads `FILEARR_VERSION`, falling back to the package version.
   - The footer shows the runtime `app_version` from `/version`, falling back to `__APP_VERSION__`.
9. **First paint in the right theme:** a tiny blocking `public/theme-boot.js` in `<head>` (CSP-safe, no inline script). It reads the same storage key and OS preference that `renderTheme()` uses and sets `.dark`, `color-scheme` and `theme-color` before CSS paints. `index.html` gains `<meta name="color-scheme" content="light dark">` and paired `theme-color` metas with `media` for light and dark. The manifest `theme_color` stays the light surface (`#ffffff`). The resolution logic is shared with `themeMode.ts` (Node-tested), and the boot file is generated from it or verified equal by a test.
10. **Maskable icon:** a dedicated `public/icon-maskable-512.png`, with the glyph inside the 80% safe zone on the light surface colour. It is generated once from `icon-512.png`; the script is not committed and its method is noted in the report. The manifest lists it as `purpose:"maskable"`, separate from `"any"`.
11. **Errors are visible and recoverable:**
    - `<svelte:boundary>` around the page outlet in `App.svelte`. Its `failed` snippet shows a StateBlock "Something went wrong on this page" with **Try again** (`reset`) and **Reload**.
    - Global `error` and `unhandledrejection` listeners plus boundary `onerror` feed a pure ring buffer (`lib/errorLog.ts`, last 20 entries: time, route without the query, message, first 5 stack lines). No request bodies, no query strings, no user data.
    - About's "Copy as Markdown" appends a "Recent client errors" section.
12. **Streaming downloads:** exports, reports, custom-report runs and backups switch to the Retrieve pattern: a 1-byte Range or `HEAD` probe that surfaces errors through `errorMessage`, then a same-origin anchor download, so the browser streams to disk. The backend must send `Content-Disposition: attachment; filename=…` on those GET endpoints; add it where missing, with tests. Anything only reachable by POST keeps the blob path, and is listed.
13. **Polling:**
    - `createPoller` gains error backoff: after N consecutive failures the interval doubles, up to 60 s, and resets on the next success.
    - `createPoller` gains ±10% jitter.
    - Jobs polls every 4 s while the summary shows any running or queued job, otherwise every 15 s.
    - All of it is pure and Node-tested.
14. **Thumbnail concurrency:** a small module-level queue caps in-flight thumbnail loads at 4. `Thumb` takes a slot when its `<img>` starts loading (after native lazy) and releases it on load or error; a removed tile releases its slot. This keeps sockets free for API calls on HTTP/1.1. The queue is a pure, tested scheduler.
15. **P9 parked items closed here:**
    - Search `pageReady` releases after min(vocabularies settled, 1 s).
    - Agents: `loaded` tracked per part. A section renders once its own parts have loaded, and a failing part shows its own Alert and retries alone; the fan-out on failure is gone.
    - The three `opacity-60` dims become the DataTable-style refresh cue.
    - Floors drop on error (`&& !error`).
    - Fleet sort survives a SubNav round trip (the controller re-applies its sort to the hash with `replaceState` when the hash has none).
    - The palette test gains `ring-offset-*` and arbitrary `[#…]`/`rgb()`/`hsl()` colour detection.
    - Dead code removed.
    - **SearchPage split → backlog** (maintainability, not delivery). P10's bundle work doesn't need it.

## P10 checklist (from the P9 status line — applies to every task)
- Keep the palette test and the DataTable refresh cue (no opacity dims).
- New async sections reserve space or show a skeleton (CLS ≤ 0.1, `cls.mjs`).
- New routes and subs get `access.ts` entries and tests.
- Reuse `memory/projects/review-2/p9-harness/`. The mock keeps its path containment and 127.0.0.1 binding.
- Mutations go only through `send()`.

## Global constraints
- Svelte 5 runes, Tailwind 4, bits-ui 2.18, vite-plugin-pwa 1.3. **No new npm or Python dependencies.** Never add `svelte-ignore`. Tokens only.
- Every task leaves green:
  - frontend: `npm run check` (0/0) · `npm run check:tests` · `npm test` · `npm run build`;
  - backend: touched pytest modules + `uv run ruff check filearr tests`;
  - full backend suite at acceptance.
- Pure logic first with Node or pytest tests (show RED → GREEN in the report).
- One commit per task (backend/frontend may be split), each ending with the session's Co-Authored-By/Claude-Session trailers.
- The entry chunk must not grow by more than 5%, and the precache must meet ruling 7's target.

## Review focus
1. `curl -I` on `/`, `/assets/<hashed>.js`, `/sw.js`, `/api/v1/version` and `/api/docs`, both direct on `:8484` and through Caddy, shows the ruled Cache-Control and security headers, with HSTS only on TLS.
2. Every route and sub in both themes shows 0 CSP violations, and the map renders tiles. `FILEARR_CSP_MODE=report-only` switches the header name.
3. Deploying a new build under an open tab shows the update toast; Reload picks up the new version, and nothing reloads until it is clicked. Deleting a lazy chunk and navigating to it recovers with exactly one reload.
4. The release image footer shows the tagged version. Dark OS plus dark preference gives a first frame that is dark (screenshot at first paint, before the app mounts).
5. A thrown render error on one page shows the boundary StateBlock, and Try again works. About's Markdown includes the error without query strings.
6. A large export downloads with flat browser memory (no Blob). A failing export shows its error inline.
7. Search grid at `:8484` (HTTP/1.1): API calls are not starved while 60 tiles load (≤ 4 thumbnails in flight).
8. All P9 sweeps stay green: overflow 58/58, axe 0, CLS ≤ 0.1.

---

## Task 1: Backend headers (cache + security + CSP) and version
**Files:** `backend/filearr/main.py`, new `backend/filearr/headers.py` (middleware + pure policy functions), `backend/filearr/config.py` (`csp_mode`), `backend/filearr/__init__.py`/`buildinfo.py` (`FILEARR_VERSION`), the export/report/backup download endpoints (`Content-Disposition` where missing), tests.
- [ ] Pure `cache_control_for(path)` and `security_headers(path, csp_mode, docs_hash)`, tested per path class (rulings 2–4).
- [ ] Middleware applies them without overriding a header the route already set (e.g. the thumbnail `immutable`).
- [ ] `/api/docs` script hash computed at startup; test that the page's inline script hash matches.
- [ ] `app_version` from `FILEARR_VERSION`, with a fallback.
- [ ] `Content-Disposition` on GET download endpoints (ruling 12), tested.
- [ ] Commit `backend: cache and security headers on every response; CSP with a report-only switch; version from the image`.

## Task 2: Caddy HSTS + deployment docs
**Files:** `docker/caddy/Caddyfile.acme` (TLS site blocks), `docker/caddy/Caddyfile.internal`, `docs-site/deployment/*.md`.
- [ ] `Strict-Transport-Security "max-age=31536000"` on TLS sites only, with no duplicated backend headers. Validate both Caddyfiles with `caddy validate` if the binary can be fetched; otherwise note it.
- [ ] Docs: headers set and by whom, `FILEARR_CSP_MODE`, custom map tile hosts.
- [ ] Commit `deploy: HSTS on TLS sites; document headers and the CSP switch`.

## Task 3: Build identity
**Files:** `Dockerfile`, `.github/workflows/build.yml`, `frontend/src/App.svelte` (footer), `frontend/src/lib/about.ts` if needed.
- [ ] `npm ci` with a required lockfile. `ARG FILEARR_VERSION` goes to the frontend build and `ENV`. `build.yml` passes it.
- [ ] The footer prefers the runtime `app_version`.
- [ ] Commit `build: version baked into the image and shown from the server; npm ci`.

## Task 4: PWA delivery and first paint
**Files:** `frontend/vite.config.ts`, `frontend/src/main.ts`, new `frontend/src/lib/swUpdate.svelte.ts`, `frontend/index.html`, new `frontend/public/theme-boot.js`, `frontend/public/icon-maskable-512.png`, `frontend/src/lib/themeMode.ts` + tests.
- [ ] Ruling 5: prompt registration and update toast.
- [ ] Ruling 6: `vite:preloadError` one-shot reload with a loop guard (pure guard tested).
- [ ] Ruling 7: precache trims and runtime CacheFirst. Report the before/after precache size.
- [ ] Ruling 9: theme boot script, metas, and a parity test with `themeMode.ts`.
- [ ] Ruling 10: maskable icon and manifest.
- [ ] Commit `frontend: offer updates instead of forcing them; recover a missing chunk; small precache; right theme on first paint`.

## Task 5: Error boundary and client error log
**Files:** `frontend/src/App.svelte`, new `frontend/src/lib/errorLog.ts` + test, `frontend/src/main.ts`, `frontend/src/lib/about.ts`, `AboutPage.svelte`.
- [ ] Ruling 11. Ring buffer redaction is tested (query strings stripped, stack lines capped).
- [ ] Commit `frontend: a page error is recoverable and shows up in About's diagnostics`.

## Task 6: Streaming downloads
**Files:** `frontend/src/lib/api.ts` (download helpers), the callers (ExportsPanel, Reports, CustomReports, backups in Jobs), tests for the pure parts.
- [ ] Ruling 12. Reuse `probeDownload`. List any POST-only path that keeps the blob path.
- [ ] Commit `frontend: exports, reports and backups stream to disk`.

## Task 7: Polling backoff/jitter and the thumbnail queue
**Files:** `frontend/src/lib/polling.ts` + test, `lib/jobs/JobsController.svelte.ts` + `lib/jobsParts.ts` (idle cadence), new `lib/thumbQueue.ts` + test, `lib/Thumb.svelte`.
- [ ] Rulings 13 and 14.
- [ ] Commit `frontend: pollers back off on errors and idle; thumbnails never starve the API`.

## Task 8: P9 leftovers and dead code
**Files:** `SearchPage.svelte`, `agentsFleet.ts` + `AgentsController.svelte.ts` + sections, `TimelinePage.svelte`, `LibraryDiagnoseModal.svelte`, `FolderTreemap.svelte`, the four floor sites, `tests/palette.node.test.ts`, `api.ts`, `configCache.ts`.
- [ ] Ruling 15, item by item; pure parts tested.
- [ ] Commit `frontend: close the P9 leftovers; drop dead exports`.

## Task 9: Acceptance
- [ ] Live stack (recipe in `review-2/live-stack.md` + P9 Task 11's notes). Run review-focus 1–8, recording headers with `curl`, CSP violations from the console, SW update and preloadError flows, a first-paint screenshot, download memory (CDP heap) and thumbnail concurrency. Write `review-2/p10-acceptance.md`.
- [ ] Full backend, frontend and agent suites.
- [ ] Commit `docs(memory): P10 acceptance`. The controller then runs the whole-branch review, one fix wave and the status line.

**Outcome (2026-12-13):** all tasks done on `claude/zealous-hypatia-yq43ut`; acceptance `review-2/p10-acceptance.md` (focus 8/8 after the fix wave). Status, parked items and the P11 checklist: `frontend-review-2.md` P10 status line.

## Backlog (not P10)
- SearchPage file split.
- Share-map admin UI (its API functions are removed here and would be re-added with the UI).
- Server-side thumbnail pre-generation for large result pages.
- `Content-Security-Policy` nonce-based `style-src` (needs the inline `style` attributes moved to classes or CSSOM).
- Semver sort for agent `version`.
