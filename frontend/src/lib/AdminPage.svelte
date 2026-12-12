<script lang="ts">
  import RbacPanel from "./RbacPanel.svelte";
  import RolesPanel from "./RolesPanel.svelte";
  import UsersPanel from "./UsersPanel.svelte";
  import SessionsPanel from "./SessionsPanel.svelte";
  import AuditPanel from "./AuditPanel.svelte";
  import LlmKeysPanel from "./LlmKeysPanel.svelte";
  import ApiKeysPanel from "./ApiKeysPanel.svelte";
  import ServiceAccountsPanel from "./ServiceAccountsPanel.svelte";
  import AuthProvidersPanel from "./AuthProvidersPanel.svelte";
  import { canSeePanel } from "./access";
  import type { AuthPrincipal } from "./api";
  import type { Sub } from "./routes";

  // Admin tab (2026-08-19): access control and platform administration only.
  // Library management moved to its own Libraries tab (LibrariesPage.svelte);
  // a user's own sessions moved to the Account page. `me` is the session
  // principal (null when auth is disabled) and gates the admin-only panels
  // (users, roles, keys, service accounts, sessions, audit — all meaningless
  // with auth off, so they stay session-gated). `authDisabled`
  // (FILEARR_AUTH_ENABLED=false) is kept for panels that exist WITHOUT auth.
  // `sub` is the section App resolved from `#/admin/<sub>` (routes.ts
  // SUBROUTES, gated by access.ts); the page does not split into sections yet.
  let {
    me = null,
    authDisabled = false,
    sub = null,
  }: { me?: AuthPrincipal | null; authDisabled?: boolean; sub?: Sub | null } = $props();
  const see = (panel: Parameters<typeof canSeePanel>[0]) => canSeePanel(panel, me, authDisabled);
</script>

<div class="mt-4">
  <div class="flex items-center gap-3">
    <h2 class="text-lg font-semibold">Admin</h2>
    <span class="text-sm text-slate-500">
      Access control, users, API keys and the security audit.
      Libraries, presets and scans are on the
      <a class="underline hover:text-accent-text" href="#/libraries">Libraries</a> tab.
    </span>
  </div>

  <!-- App.svelte only mounts this page for an admin (access.ts), and every
       panel is still checked against the same table. -->
  {#if see("roles")}<RolesPanel />{/if}
  {#if see("rbac")}<RbacPanel />{/if}

  {#if see("llmKeys")}<LlmKeysPanel />{/if}
  {#if see("apiKeys")}<ApiKeysPanel />{/if}
  {#if see("serviceAccounts")}<ServiceAccountsPanel />{/if}

  {#if see("users")}<UsersPanel {me} />{/if}
  {#if see("authProviders")}<AuthProvidersPanel />{/if}
  {#if see("sessionsAdmin")}<SessionsPanel view="admin" />{/if}
  {#if see("audit")}<AuditPanel />{/if}
</div>
