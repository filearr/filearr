# Frontend P8 — Admin and agents correctness (implementation plan)

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Date:** 2026-12-08 · **Rulings:** owner-accepted 2026-12-08 (all ten as proposed, incl. 2, 3, 6, 7, 9 which change API behaviour for existing keys/clients) · **Spec:** `memory/projects/frontend-review-2.md` §"P8" (the C-series) + the **P8 checklist** in its P7 status line · **Findings detail:** `memory/projects/review-2/C-agents-admin-auth.md` (C1–C4, I1–I28, M1–M30; line numbers there are stale — the 2026-12-08 audit below is current).
**Branch:** `claude/frontend-p8-admin-agents` off `main`.
**Goal:** Admin, auth and agent pages behave correctly under real use: a save never erases a stored secret, no role is shown a control that can only 403, the instance can never be locked out, key and role forms store what the operator picked, and the Agents page shows the fleet as it is now (fresh rows, fresh effective config, honest actions).

**Not in this plan (already on `main` after P7, outside the frontend plan):** session-rotation logout fix (2a4aee5 + 7d40446: atomic rotation, cookie on every response, previous token valid until the new one is used), stats caching (2170389), scheduled backups (4651318). Later main commits (embed drain 6b76d99, search paging 5711230, agent renew-after-expiry 8f0a89d) are also outside it. **Constraint from 2a4aee5:** any auth work here (login, logout, 401 hook, Sessions panel) must keep the rotation contract — never drop or rewrite the session cookie client-side, and treat a 401 as "re-probe", not "logged out", until `/auth/me` confirms.

## Audit (2026-12-08, current code)
Two read-only audits of every C-series ID against current code (admin/auth half: 53 IDs; agents half: 16 IDs). C4 re-verified by hand.
- **Fixed already (P3/P5/P7):** C1, C2, C3, I1, I3, M2, M8, M15, M26, M28, M29 (in effect), I28 thumbUrl half.
- **Partial:** I4 (no confirm-password; 403 disabled reads as bad password), I10 (no "I have saved it" dismiss), I14 (errors fixed; warnings/relPath/ceilings/IdP-groups open), I17 (row errors fixed; no poll of `listAgents`, frozen `isOnline`, silent success, unguarded `refresh`), I25 (Modal + dirty done; publish-now confirm, raw pane), I27 (hints done; `Date.parse`, cron `?`), M1 (sso_error cleared; `warning` never shown), M3 (`ldap_enabled` missing from `AuthStatus`), M4 (cookie max_age fixed; `authx.py` docstring says Strict), M6 (`previewTheme` persists), M7 (no email edit / "(you)" / confirm password), M13 (`applies_to` unexposed), M14 (auto-refresh drops older pages; no `critical`), M16 (back button, dry-run, reclassify confirm), M18 (404 swallowed), M20 (ids not `encodeURIComponent`-ed), M23 (no https/hash; tooltip asks for an admin key), M25 (dead exports, empty `onMount`, bits-ui comments), M27 (Help double text).
- **Open:** **C4** (critical — redacted `ldap_directories` PUT back without `bind_password` → `authconfig._merge_endpoints` pops every stored endpoint password), I2, I5, I6, I7, I8, I9, I11, I12 (a, b, d, e), I13, I15, I16, I18, I19, I20, I21, I22, I23, I24, I26, M5, M9, M10, M11, M12, M17, M19, M21, M22, M24, M30.
- **New (audit):** key forms clear `newAccountName` before the mint succeeds (retry asks to name it again); `LlmKeysPanel` hides a failed account load; config-group reorder PATCH leaves no version trail; `refresh()` snap-back refetch outside `latest()`; failed reorder's `reloadGroups()` in `catch` can throw over `reorderErr`; purge-confirm matches on `errorMessage()` output; `AccountPage` password-change double message when the re-probe fails.
- **Split proposal (AgentsPage, 4,288 lines):** not done; stays in **P9** (page structure ruling from P5). P8 extracts only the pure helpers it needs to test.

## Rulings (orchestrator; owner-accepted 2026-12-08)
1. **Backend fixes ride in this branch** (as P7): single deployment, one image, no forward-compat shims; every backend change has pytest coverage.
2. **Scopes (I15, I16).** Fleet commands (suspend, maintenance, re-extract, reconcile, inventory, rehash, update trigger, release-rollout create/cancel/promote) move to `admin`, matching `list_agents`/`rehash_sweep`. `/system/logs` and `/agent-commands*` move to `admin`. `/system/about` stays `read` but drops host/agent-grade fields for non-admins. **Impact:** any automation using a `write` key for fleet commands gets 403 after deploy — release note required.
3. **API-key scopes (I9).** `write` implies `read`, `admin` implies both: expanded at mint (`MintRequest`) AND in the verifier, so existing write-only keys start reading (fixes keys that could never read; widens nothing beyond what `write` already implies in the UI copy).
4. **Last admin (I7):** the server refuses (409, structured `code: "last_admin"`) any PATCH/DELETE that would leave zero enabled principals holding the admin scope — demote, disable, delete, including self. FE reverts the row and shows the reason beside it; the current user's row is marked "(you)".
5. **Secrets (C4, I12d, M19):** every secret-bearing config follows the P7 rule — absent or `SECRET_UNCHANGED` = keep, `""` = clear (only via an explicit "Clear stored secret" control), moving a stored secret (server/host change) requires re-entry. `_merge_endpoints` treats an absent `bind_password` on a known `server` as keep and strips `has_*` echo keys. Typed secrets are dropped from component state after save/test, success or failure.
6. **Config-group publish while a rollout is live (I26).** A plain publish on a group with an active rollout is refused (409 `code: "rollout_active"`) unless the body sets `supersede_rollout: true`, which cancels the live rollout in the same transaction. The dialog shows the live rollout and offers "Cancel rollout and publish".
7. **Origin check (M5).** Mutating requests authenticated by the session cookie must carry an `Origin` (or `Referer`) matching the request host or `FILEARR_ALLOWED_ORIGINS`; Bearer-key requests are exempt. 403 `code: "origin_mismatch"`.
8. **Command history (I21):** the tooltips' promise is kept, minimally — each expanded agent row lists its last 20 commands (`listAgentCommands`, state, failure reason) with Cancel on queued ones. Share maps, CA OTT and principal-aliases UIs stay out of scope (backlog); their dead exports are removed in P10 with the rest of the dead code.
9. **Stream tokens (I28):** single-process is the supported deployment; the app logs an error at startup when `WEB_CONCURRENCY`/`--workers` > 1 and the docs say so. No Postgres-backed tokens in P8.
10. **Agents page polling (I17/I18):** the 15 s poller also refreshes the current agents page and every expanded row's effective config; `AgentOut` gains `online: bool` computed server-side from the same threshold `agentmon` uses; "now" is a ticking `$state`. One `refreshGate` for the page (P7 pattern).

## P8 checklist (from the P7 status line — applies to every task)
- Admin forms reuse the P7 patterns: **changed-fields PATCH** (`libraryPayload.ts` shape), **field errors from 409/422 `loc`**, **`refreshGate`** for post-action refresh, **`connectSse`** for any new stream, **keyset cursors** (not offsets) for append-only lists (audit, command history).
- Any new or touched secret-bearing config applies ruling 5.

## Global constraints
- Svelte 5 runes, Tailwind 4, bits-ui 2.18. No new npm dependencies. **Never add `svelte-ignore`.** Tokens only; kit components for every control/state (`Field`, `Alert` beside the action, `StateBlock`, `Badge`/`toneForStatus`, `confirm()`/`promptText()`, `Modal` with `dirty`).
- Every task leaves green, from `frontend/`: `npm run check` (0/0) · `npm run check:tests` · `npm test` · `npm run build`; backend tasks, from `backend/`: touched pytest modules + `uv run ruff check filearr tests` (format only touched files). Full backend suite at the end of Task 1 and at acceptance.
- Pure logic first with Node tests (RED → GREEN evidence in the report). No `{@html}`. Dates/bytes through `format.ts`.
- Each task: one commit, `frontend:` or `backend:` prefix. No page splits (P9).

## Review focus
1. Saving the AD directory-sync panel without typing a password keeps every endpoint's stored bind password; Test succeeds afterwards. Clearing needs the explicit control.
2. A `viewer` and an `editor` never see a control that can only 403 (Admin nav, RBAC/LLM panels, custom fields, Updates, Logs, Agents); a typed `#/admin` / `#/agents` shows a "needs admin" `StateBlock`, not 403 banners.
3. The last enabled admin cannot be demoted, disabled or deleted — not even by themselves; the row reverts and the reason shows beside it.
4. On the Agents page an agent going offline/online shows within one poll without reload, and its expanded effective config changes after a group publish.
5. Clone a role, edit its scopes, save → stored scopes are the edited ones; a key minted with only `write` can read.

---

## Task 1: Backend contract fixes
**Files:** `backend/filearr/authconfig.py`, `api/auth.py`, `api/roles.py`, `api/api_keys.py`, `security.py`, `audit.py` + `api/audit.py`, `api/system.py`, `api/agent_commands.py`, `api/agent_updates.py`, `api/agents.py`, `api/agent_config_groups.py`, `api/presets.py`, `main.py` (origin check, worker-count warning), `authx.py` (docstring); tests per item.
- [x] C4: `_merge_endpoints` — absent `bind_password` on a stored `server` = keep; `has_*` keys stripped on input; `""` clears. Regression test: GET → PUT the GET body verbatim → passwords intact.
- [x] I7: last-enabled-admin guard on PATCH (role/disabled) and DELETE, self included; 409 `{code:"last_admin"}`; counts principals whose role carries the admin scope, not the literal role name.
- [x] I8: role create — `clone_from` fills only fields the body omits.
- [x] I9 (ruling 3): scope expansion at mint and in the verifier.
- [x] I13: `GET /audit/event-types` from the `audit.py` vocabulary.
- [x] I15/I16 (ruling 2): scope moves; `/system/about` field filter for non-admins.
- [x] I17 (ruling 10): `AgentOut.online`.
- [x] I19: config-group PATCH — `description` cleared via `model_fields_set`; `if_version` → 409 `{code:"version_conflict", current_version}`; `POST /agent-config-groups/reorder` (atomic priorities, one history entry).
- [x] I24: `ForkIn` takes `patterns`/`caveat`/`label` (one atomic fork).
- [x] M12: preset PATCH `if_version` precondition.
- [x] I26 (ruling 6): `rollout_active` 409 + `supersede_rollout`.
- [x] M5 (ruling 7): Origin check middleware.
- [x] M11: verify the role-delete guard is server-side (409 when users hold the role); add it if not.
- [x] M21: refuse commands to `pending` agents (409 `{code:"agent_pending"}`).
- [x] M22: agent delete 409 → `{code:"agent_owns_data", ...}`.
- [x] M24: `list_agents` resolves update targets / effective config per distinct group set, not per row.
- [x] I28 (ruling 9): startup error log when more than one worker process.
- [x] M4: `authx.py` SameSite docstring corrected.
- [x] Full backend suite green (3761 at 7e5aa7e). Split into 9d1fdf8 (auth/users/roles/keys/audit/system/origin) + 7e5aa7e (agents/config groups/presets) + 7dbaafd (if_version vs newest published version). FE contract: errors are `detail: {code, message, ...}`; config-group saves send `if_version = group.latest_version`; reorder/version/error shapes in the SDD task-1b report.

## Task 2: Role gating and routes
**Files:** `App.svelte`, `routes.ts` + test, `AdminPage.svelte`, `LibrariesPage.svelte` (custom fields), `JobsPage.svelte` (Updates, Logs), `AgentsPage.svelte` (`me` prop), new `src/lib/access.ts` + test.
- [x] I2: `access.ts` — one table "page/panel → required capability" read by nav, page and panel; `isAdminPrincipal(me)` hides Admin/Agents nav and admin-only panels; direct navigation shows a "needs admin" `StateBlock`.
- [x] M30: `routeFromHash` strips `?…` before the page lookup (keeps `#/search?` behaviour); vectors in the routes test.
- [x] Commit `frontend: hide admin-only pages and panels from roles that would 403` (355462c). Also: `errorMessage` renders structured `detail.message`, `errorCode(e)` exported; About skips host fields omitted for non-admins. 889 node tests.

## Task 3: Auth providers
**Files:** `src/lib/authProviderPayload.ts` (new) + test, `AuthProvidersPanel.svelte`, `api.ts` (`AuthStatus.ldap_enabled`).
- [x] C4 + I12a: `buildAuthProviderPayload(form, stored)` — changed fields only, secrets per ruling 5, `ldap_directories` round-trip keeps per-endpoint `bind_password` as `SECRET_UNCHANGED`; vectors incl. the C4 regression.
- [x] I12b: the two attribute keys shared by LDAP and Directory live in one place (Directory form shows them read-only with "set under LDAP" — ruling from C-report question 8, directory overlay wins today).
- [x] I12d: per-secret "Clear stored secret" control; I12e: `oidc_link_by_email` enable asks `confirm()` (account-takeover risk explained).
- [x] M19: typed secrets cleared from `form` after save/test.
- [x] Commit `frontend: auth providers keep stored secrets, send only changed fields` (941ea6b; 915 node tests) + backend addendum 16774f0: env-sourced auth secrets never returned (endpoint `has_bind_password`), env endpoint passwords kept by `server` on first console save, cert-fetch AIA lookups bind with service credentials only to the configured LDAP host (others anonymous).

## Task 4: Users, roles, keys, service accounts
**Files:** `UsersPanel.svelte`, `RoleForm.svelte`, `RolesPanel.svelte`, `ApiKeysPanel.svelte`, `LlmKeysPanel.svelte`, `ServiceAccountsPanel.svelte`, new `src/lib/rolePayload.ts`, `keyScopes.ts`, `serviceAccounts.svelte.ts` (shared store) + tests.
- [x] I7 FE: optimistic role/disable edits revert on failure, `last_admin` reason beside the row, "(you)" marker; M7: email edit, confirm-password on reset.
- [x] I8: `rolePayload` (no `clone_from` after a client clone; default actions = API defaults; empty-ceiling warning); M11: builtin-role edit warning, delete guard reads server 409.
- [x] I9: `keyScopes.expand()` — write ticks and locks read, admin ticks all.
- [x] I10 + M19: "I have saved it" dismiss nulls `minted`; I11: after creating the account set `mintAccount` to it, keep `newAccountName` until the mint succeeds, reload accounts in `finally`, default to the first enabled account; M9: one shared accounts store, revoke 404 = already gone; M10: LLM key form offers `libraries`, `content_access`, `reveal_paths`, `rate_limit`; `path_scope` via the library path picker.
- [x] Commit `frontend: users, roles and keys store what was picked; never lock out the last admin` (6ef8d84; 955 node tests). Pure modules: rolePayload, keyScopes, userPayload, keyMint, ltreeScope (mirrors rbac.encode_path_label; vectors pin it); shared serviceAccounts store.

## Task 5: Login, account, preferences, audit, logs
**Files:** `LoginPage.svelte`, `AccountPage.svelte`, `App.svelte`, `theme.svelte.ts`, `AuditPanel.svelte`, `LogsPanel.svelte`, `SessionsPanel.svelte`, `api.ts`; new `src/lib/loginErrors.ts` + test.
- [x] I4: bootstrap confirm-password; `loginErrors` maps 403 disabled ≠ bad password; M1: http-credentials `warning` as a toast after `onAuthed`, SSO failure reason shown; M3: `ldap_enabled` hint.
- [x] I5: Account profile seeded once per `me.id` / after its own save; M6: `previewTheme` no longer persists; password-change double message fixed (single path through the 401 hook).
- [x] I6: header Theme/Paths save to the account (`putMyPreferences`, debounced) when signed in.
- [x] I13: event-type select from `GET /audit/event-types`; keyset cursor keyed to the APPLIED filters (a filter change resets it).
- [x] M14: Logs auto-refresh merges new rows on top instead of replacing loaded older pages; `critical` level.
- [x] Commit `frontend: login errors, account seeding, saved header prefs, audit vocabulary, logs paging` (b0b5d20; 971 node tests). Disabled local account stays a 401 like a bad password (anti-enumeration; ruling). Pure: loginErrors, logsMerge, auditFilters, preferences.

## Task 6: RBAC, presets, custom fields, taxonomy
**Files:** `RbacPanel.svelte`, `PresetsPanel.svelte`, `CustomFieldsPanel.svelte`, `TaxonomyPage.svelte`, `pathlinks.ts` (`relPathUnder`) + tests.
- [x] I14: `relPathUnder(root, path)` segment-safe (no `/media2` under `/media`); grant `warnings` shown after create; role ceilings shown; scope column humanised; `gSubjectId` reset on kind flip; IdP-sourced groups read-only.
- [x] I24 + M12: one-call fork; edits send `if_version`, 409 → "changed by someone else — reload"; 500-pattern / 512-char limits client-side.
- [x] M13: custom field `applies_to`.
- [x] M16: back button label/target agree; "Sync built-in seed" previews with `dryRun` first; "Reclassify items" confirm + banner after taxonomy edits.
- [x] Commit `frontend: rbac grants, presets, custom fields and taxonomy fixes` (70d5a5b; 982 node tests). IdP groups keyed on group `source`; taxonomy back button → Libraries.

## Task 7: Filter builder
**Files:** `filterBuilder.ts` + test, `FilterBuilderPage.svelte`, `help.ts`.
- [x] I22: emit `file_category` (not `type`); every emitted key ∈ the Search param vocabulary (test against `searchparams.ts`); unmapped conditions handed to Search and shown there (not set on an unmounting page); `HELP.filter_builder` matches.
- [x] I23: `quoteIfNeeded` escapes quotes; meta/cf values quoted when they contain whitespace; key lowercased + validated; codec vectors.
- [x] M17: debounce `$effect` cleanup; tag type-ahead debounced + `latest()`; preview pager (offset); "Save as custom report" uses the previewed columns.
- [x] Commit `frontend: filter builder hands Search what it can filter, quotes values safely` (bb798eb; 993 node tests). Values with `"` are rejected inline (grammar has no escape); unmapped conditions shown on Search via `handoff.setSearchNotice`.

## Task 8: Agents — fleet table and commands
**Files:** `AgentsPage.svelte`, new `src/lib/agentsFleet.ts` (+ test: online/now, pending gating, effective-cache invalidation, purge code), `AgentStatusPanel.svelte`, `api.ts`.
- [x] I17 + ruling 10: poll `listAgents` (current page) via one `refreshGate`; `online` from the server; ticking `now`; success toasts per action; snap-back refetch inside the gate.
- [x] I18: effective-config cache with `invalidate(agentId?)`, called by group save/rollback/reorder/rollout actions and refreshed for expanded rows on each poll.
- [x] M21: actions only for `active` agents (pending: "waiting for first check-in"); M22: purge offer keyed on `code`, not text.
- [x] I21 (ruling 8): per-agent command history (keyset cursor, cancel queued, failure reason); tooltips point at it.
- [x] M18: `AgentStatusPanel` 404 stops polling with a message.
- [x] Commit `frontend: agents table stays current; honest actions and command history` (9c3b2fe) + review fix d20d2ab (every post-mutation reload through the forced gated refresh; plain poll = agents page, summary, rollouts, sweeps, expanded row — groups/tokens only on forced). 1007 node tests. Revoke stays on pending agents (cancel enrolment).

## Task 9: Agents — config groups and policy
**Files:** `AgentsPage.svelte` (dialog), new `src/lib/configGroupPayload.ts` (`buildSettings`/`settingsToForm`/`formToSettings` extracted) + test, `agentPolicyDoc.ts` + test.
- [x] I19: description clears; `if_version` sent, 409 → reload prompt; reorder via the new endpoint (no two-PATCH tie workaround); failed reorder keeps `reorderErr`.
- [x] I20: inventory block emitted when any inventory field is non-default or the stored doc had one (explicit disable round-trips).
- [x] I25: "Save & apply now" confirms with the member count; raw JSON pane live (or labelled snapshot) and part of `dirty`.
- [x] I26 (ruling 6): live-rollout banner in the dialog; "Cancel rollout and publish".
- [x] I27: `update_not_before` strict ISO-8601 (zone suffix offered); `scan_cron` via `scheduleNext.cronProblem`.
- [x] M23: lifecycle one-liner warns on plain http, shows the script SHA-256, tooltip asks for a narrow key; M25: empty `onMount`, unused `last_seen_at`/`role_ceilings` types, stale bits-ui comments removed (dead exports → P10).
- [x] Commit `frontend: config groups clear, version-check and reorder atomically; policy validators match the server` (1480a9d) + review fix 071d13a (saves compare against the stored doc rebuilt through the form — metadata edits never publish; `update_not_before` accepts Python `fromisoformat` forms, unchanged stored value warns only). 1029 node tests. No script SHA-256 (backend serves per-request script) → backlog; changed-fields-only saves (re-push = rollout promote).

## Task 10: Acceptance
- [x] Browser flows on a local stack (recipe: `review-2/p7-acceptance.md` header — PG18 + Meili v1.53.1 containers, uvicorn, `.venv/bin/procrastinate` worker, `vite preview`) for the five review-focus items, run as admin, editor and viewer; agents via a seeded `agents` row + heartbeat updates (no real agent needed for 4). axe 0 new vs P7 (Admin sub-panels, Agents, Account, Login, Filter builder; desktop + phone; light + dark).
- [x] Whole-branch review (two halves: backend + admin/auth; agents + filter builder). Fix confirmed findings.
- [x] Update `frontend-review-2.md` status line with the P8 outcome and the P9 checklist.

**Outcome (2026-12-10):** acceptance `review-2/p8-acceptance.md` — 5/5 flows PASS, axe 0 new vs P7. Whole-branch review: ready after fixes → one fix wave (fcc9fab..71b01da): vite proxy keeps Host; reverse-proxy docs + `docs-site/deployment/upgrades.md`; server-side secret rebind (`secret_rebind_required`) incl. directory endpoints inheriting the global bind only on the login server; LDAP/OIDC login never demotes the last admin (`role_demotion_refused` audit); rollout worker locks group→rollout, forward-only `current_version`; non-admin 403 sources gated (backups, alert channels/rules, Jobs operator controls, report-schedule writes via new `write` capability); OIDC/directory reads through `effective_settings`; key mint busy guard + unsaved-key keep; LLM `path_scope` validated. **Backlog (parked):** TLS-downgrade fields (`ldap_start_tls`/`allow_plaintext`/`tls_verify`/CA, and per-endpoint transport overrides) not bound to the stored secret; AIA bound lookup over CERT_NONE to the configured host; lifecycle script SHA-256 route; shared filter codec vectors; deferred UI minors in the SDD ledger summary.
