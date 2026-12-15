# P10: performance, PWA, delivery

**Goal:** a deployed update reaches the browser cleanly, pages load and poll less, and responses carry security headers.
**Branch:** `claude/frontend-p10-delivery` off `main`. **Sources:** frontend-review-2.md (P10), review-3 TRIAGE (F-ids).
Execution: inline, one commit per group, full checks before merge. Rulings below are my recommendations, adopted under the
owner's standing "go with your recommendation" (2026-12-11) and "work on 5" (2026-12-15).

## Rulings
1. Cache: `/assets/*` (hashed names) immutable for a year; everything else from the SPA mount `no-cache` (revalidate by ETag).
2. The SPA mount is gzip-compressed by the backend itself, so plain-HTTP :8484 benefits; Caddy passes it through.
3. Security headers come from the backend, not Caddy, so both ways in are covered. CSP only on the SPA shell; Swagger and the
   mkdocs manual need inline scripts and get the other headers only. `FILEARR_FRAME_ANCESTORS` (default `'self'`) for dashboards
   that embed the console. No HSTS: homelab hosts are often reached over plain HTTP too.
4. Service worker `prompt`: a persistent "New version" notice with Reload; a failed lazy chunk reloads the page once by itself.
5. Dark-mode flash: a small external blocking script (`/theme-init.js`), so CSP needs no inline allowance.
6. Backups and stored exports download through a plain link (the browser streams to disk). Live report exports keep the
   fetch path because their errors must be shown in the page.
7. Search grid virtualisation (F-23) and the DataTable double render (F-36) are parked: large, no measured problem.

## Tasks
- [x] 1 Static delivery: cache headers, gzip, security headers, tests (backend)
- [x] 2 Service worker prompt + chunk-failure reload + precache trim (F-13, F-93), theme-init, maskable icon/theme colour
- [x] 3 Error boundary and client error log in About's copy (D17)
- [x] 4 Streaming downloads (F-01)
- [x] 5 Fewer requests: shared library cache (F-30c, F-83), Browse folders (F-30), copy counts (F-27), search facets/debounce
       (F-29b), Libraries stats (F-39), Jobs gate (F-42), item detail lazies (F-80)
- [x] 6 Build: npm ci in the Dockerfile, Button chunk (F-92)
- [x] 7 Docs, upgrade note, acceptance in a real browser, merge, publish

**Outcome (2026-12-15):** done. Parked: F-23, F-36 (ruling 7), F-28 map paging, F-39 (whole /stats read once per page open),
F-59c, F-66 admin list caches, F-80 eager detail requests, F-92 (the Button chunk is the shared Svelte runtime, not waste).
Verified by the P11 browser tests: update prompt, missing-chunk reload, dark first paint, error boundary, viewer role.
