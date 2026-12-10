# P7 ops pages acceptance — review-focus flows 1–5 + axe

- Date 2026-12-08. Branch `claude/p7-followups` (P7 merged into main, plus the three post-P7 main commits — session-rotation logout fix, stats caching, scheduled backups — which are outside the frontend plan). Code under test: main at 8f0a89d + the acceptance fix commit 7b140f4.
- Stack (local, throwaway): Postgres 18 (test container, DB `filearr_accept`), Meilisearch v1.53.1 container, API `uvicorn filearr.main:app` :8000 with auth on, procrastinate worker (`.venv/bin/procrastinate … worker --concurrency 4`; `uv run` in a detached shell exits 120/1 silently — launch the venv binary), production build served by `vite preview` :4173. Two libraries: "Sample Media" (27 files: png/txt/csv/md/wav, unicode folder, 4-deep nesting) and "Bulk" (5,000 txt files, mtime 2015-01-01). Signed in as `admin` via `POST /auth/login` in each Playwright context.
- Harness: Playwright-core 1.65 driving system Chrome, `serviceWorkers: 'block'`, axe-core 4.14.1. Scripts/outputs in the session scratchpad (`p7live/accept/`: `f1.mjs`–`f5.mjs`, `f2b.mjs`, `axe.mjs`, `axe-p6.json`, `axe-p7.json`, `shots/`).
- **Tally: 5/5 review-focus flows PASS** (flow 2 after fix 1), **axe 0 new vs P6** (after fix 2).

## Flow table

| # | Review focus | Result | Evidence |
|---|---|---|---|
| 1a | Edit a library while the scheduler flips `enabled` | PASS | Edit modal open → API `PATCH {enabled:false}` (200) → change Description → Save. The UI's PATCH body is exactly `{"description":"edited during flip"}`; server after: `enabled=false`, description saved, modal closed. |
| 1b | Duplicate name → inline Name error | PASS | "Bulk" renamed to "Sample Media" → 409; Name input `aria-invalid=true`, described by `a library named "Sample Media" already exists`; Save-side Alert "Not saved: a field needs attention"; no rename stored. |
| 2 | 60 scoped runs newer than a running full scan | PASS after fix 1 | DB-seeded: full run `running` (10 min old) + 60 newer `running` scoped runs. Row shows the full run ("running… — seen …"), Stop (keep progress) + Cancel (abort), scoped summary "targeted: Documents/sub60 · running". After a stats UPDATE + `pg_notify` the row went 5,555 → 4,321 within 3 s over one stream. **Before the fix** (see Fixes) the row never updated: 61 EventSources, full run's never connected, any other fetch > 10 s. |
| 3 | Failed scan shows its reason on the row | PASS | DB-seeded failed full run with `stats.error`; row: "failed just now — seen 3 OSError: [Errno 5] Input/output error: …" with no dialog opened. (P6 build on the same data: "failed 11 min ago — seen 3", no reason.) |
| 4 | Monthly 01:00 in UTC+2 refused | PASS | Context `timezoneId: Europe/Athens` (offset −120). Monthly, day 1, 01:00 → alert "01:00 local is 23:00 UTC on the previous day, so the stored schedule would run on a different day of the month (and skip short months). Pick a time from 02:00 to 23:59, or use Advanced (cron)…"; Save disabled; 0 PATCH; stored `scan_cron` null. Control 03:00 → no alert, "Next runs: 2027-01-01 03:00 · 2027-02-01 03:00 · 2027-03-01 03:00". |
| 5 | 5,000-row canned report download | PASS | Reports → "Not modified in years" → Download ▾ → CSV: `filearr-stale_files-20261209.csv`, 5,001 lines (header + 5,000). |

## axe — P6 build (940000d) vs P7 build, same stack and data

Pages: libraries, jobs, alerts, reports, timeline + Library edit dialog; desktop 1440×900 and phone 390×844; light and dark (24 scans each side).

| Scan | P6 | P7 | Delta |
|---|---|---|---|
| libraries / alerts / reports, all 4 variants | clean (dark libraries: contrast 2) | same | 0 (same nodes: Custom fields intro `.max-w-2xl` + its `code`) |
| jobs light ×2 / dark ×2 | clean / contrast 55, 53 | clean / contrast 55, 55 | 0 rule-new; node count tracks log/job rows on screen (52–55 across runs), pre-existing P9 palette items |
| timeline ×4 | clean | **label-content-name-mismatch 2** → clean after fix 2 | 0 |
| Library edit dialog ×4 | n/a — the P6 modal does not open against the post-P7 backend (dropped `enabled_extension_groups`) | light clean; dark contrast 2 | 0 new: the 2 nodes are the Libraries-page intro behind the modal (same nodes as the page row above) |

## Fixes made in this task (commit 7b140f4)

1. **Libraries opened one SSE per active run** (`syncStreams` → `planStreams(all active ids)`). Over HTTP/1.1 Chrome allows 6 sockets per host and an EventSource holds one for life: with ≥ 6 active runs the page starved itself — the row's own run never streamed and every request (incl. the 30 s running-list poll) queued > 10 s. Behind an HTTP/2 proxy this is masked; on the direct app port it is not. Now `streamTargets(running)` = the run each library row shows (`rowScan`), and `planStreams(..., MAX_SCAN_STREAMS = 3)` caps open streams (kept streams count first). Other active runs update from the poll. 2 new node tests (RED → GREEN).
2. **Timeline bar `aria-label` omitted its visible text** ("5K" / period) → axe `label-content-name-mismatch` (new since P6, from the Task 9 compact counts). The bar is named by its content: compact count `aria-hidden`, period label visible, ` UTC, 5,000 items` sr-only.

Gates after fixes (from `frontend/`): `npm run check` 0/0, `check:tests` clean, `npm test` 878 pass, `npm run build` ok.

## Console

All flows: 0 page errors, 0 Svelte warnings. Expected `Failed to load resource`: 409 (flow 1b), 405 (script's own `GET /libraries/{id}` probe — no such route; the script reads the list). The pre-fix flow 2 run logged `net::ERR_NETWORK_CHANGED` on stalled requests.

## NOT EXERCISED (and why)

- Per-task flows beyond the five review-focus items (delete-impact confirm, alerts channel secret re-entry, events cursor, jobs backups poll, exports Retry-After, treemap small-folder list, archive truncation): covered by the Task 2–9 node tests and the two-half branch review, not driven in the browser here.
- Fallback "failed (no reason recorded)" and SSE `error.detail` capture: unit-tested (`failedReason`/`scanRunReason`); only the `stats.error` path was driven.
- Flow 2 used DB-seeded runs (a real 60-way concurrent scoped scan is not practical locally); Stop/Cancel were shown but not clicked (the seeded run has no job).
- Libraries with > 3 libraries scanning at once (the cap's poll-only rows) — logic unit-tested only.
