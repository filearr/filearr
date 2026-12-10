# P8 admin and agents acceptance — review-focus flows 1–5 + axe

- Date 2026-12-09/10. Branch `claude/frontend-p8-admin-agents` (base `28c7dc1`, head `71b01da`, 39 commits incl. the final-review fix wave).
- Stack (local, throwaway; recipe in `p7-acceptance.md`): Postgres 18 test container (DB `filearr_accept`), Meilisearch v1.53.1 container, uvicorn :8000 with auth on, `.venv/bin/procrastinate` worker, production build via `vite preview` :4173 (P8) and the P7 build (`28c7dc1`) on :4174 for the axe baseline. Seed: admin (bootstrap), `admin2` (admin), `editor` (global role `user`), `viewer`; library "Sample Media"; AD directory-sync config with two cross-forest endpoints each holding a stored bind password; agents `alpha` (active, cert bound) and `beta` (pending) seeded in SQL; config group "Fleet A" with `alpha` as member.
- Harness: Playwright-core driving system Chrome, `serviceWorkers: 'block'`, axe-core 4.14.1; scripts `p7live/accept/p8/f1.mjs`–`f5.mjs`, `axe.mjs` (session scratchpad). Stored passwords checked by decrypting through `authconfig.effective_settings`.
- **Tally: 5/5 review-focus flows PASS** (flow 2 after the fix wave), **axe 0 new nodes vs P7** (36 scans).

## Flow table

| # | Review focus | Result | Evidence |
|---|---|---|---|
| 1 | Directory-sync save keeps stored bind passwords | PASS | Untouched Save sends no request; editing Domain sends exactly `PUT /auth-config/directory {"ldap_directory_domain":"ACME2"}`; both endpoint passwords decrypt unchanged after save and after Test. Test against unreachable DCs now shows the per-endpoint reason (`✗ acme: connection_failed: invalid server address`), was a bare `✗` (fixed in the wave). |
| 2 | Viewer/editor never see a control that can only 403 | PASS after fix wave | Admin/Agents nav hidden; typed `#/admin` / `#/agents` → "This page needs the admin role." StateBlock. **First run:** viewer + editor still fired `GET /system/backups` (Jobs) and `GET /alert-channels`, `/alert-rules` (Alerts); **second run:** `GET /alert-channels` from the Report schedules panel. Final run: 0 forbidden requests for viewer, editor and admin across every nav page. |
| 3 | Last enabled admin can't be demoted/disabled/deleted (incl. self) | PASS | With `admin2` disabled: own role → User asks "Change your own role?" → 409 `last_admin`, select reverts to Administrator, reason beside the row; `DELETE`/`PATCH disabled` on self → 409 `last_admin`; "(you)" marker shown. |
| 4 | Agents table and effective config stay current without reload | PASS | `alpha` online → `last_seen_at` aged 2 h in SQL → row shows "offline 2 h ago" 13 s later; pending `beta` offers only revoke/delete with "waiting for first check-in"; expanded effective config shows `debug` 3 s after a group publish (`PATCH … {settings, if_version: latest_version}` → 200). |
| 5 | Cloned role stores edited scopes; write-only key reads | PASS | New role cloned from viewer + `write` ticked → POST body `scopes:["read","write"]`, no `clone_from`; stored role = edited. API key minted with `["write"]` → stored `["read","write"]`, Bearer `GET /libraries` → 200. Key form: ticking write ticks and locks read. |

## Found by acceptance (fixed in the wave)
- **Dev/preview proxy 403s every mutation** (`vite.config.ts` shorthand implies `changeOrigin: true`, Host rewritten → Origin check refuses). Fixed (`changeOrigin: false, xfwd: true`, b5f09fb); final F2/F3 runs used no `FILEARR_ALLOWED_ORIGINS` override. Same class in deployments: proxies that rewrite Host or drop `X-Forwarded-Proto` — documented in `docs-site/deployment/upgrades.md` + proxy sections.
- Non-admin 403s on Jobs/Alerts/Report schedules (flow 2) and the bare `✗` Test result (flow 1).

## axe — P7 build (28c7dc1) vs P8 build (71b01da)
Pages admin, agents, account, filter-builder, jobs, alerts, reports, libraries + the Library edit dialog; desktop 1440×900 and phone 390×844; light and dark (36 scans per side). **0 new violation nodes** (set diff of rule id × target). Pre-existing dark-theme `color-contrast` nodes unchanged (admin 9, account 3, filter-builder 1, jobs 50, libraries 2, dialog 2) — P9 palette items.

## Suites at head
Backend 3801 passed, 1 failed (`test_errors_t11::test_per_run_counter_increments_atomically` — passes 3/3 alone, file untouched by the branch; the run took 24 min under acceptance-stack load). Frontend `check` 0/0, `check:tests` clean, 1038 node tests, build ok.

## NOT EXERCISED
- Real LDAP/OIDC servers (Test success path, login-time last-admin guard I-4 is unit/integration-tested only).
- A real agent (flow 4 used SQL-seeded rows); command history cancel against a live agent.
- Config-group dialog flows in the browser (supersede, version conflict, raw pane) — covered by node + pytest only.
- Docs site build (mkdocs not installed locally).
