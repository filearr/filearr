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
  import CustomFieldsPanel from "./CustomFieldsPanel.svelte";
  import PresetsPanel from "./PresetsPanel.svelte";
  import ImportConnectionsPanel from "./ImportConnectionsPanel.svelte";
  import { allowedSubs, canSeePanel } from "./access";
  import type { AuthPrincipal } from "./api";
  import { SUB_LABELS, subHash, type Sub } from "./routes";
  import { SubNav } from "./ui";

  // Admin tab (2026-08-19): access control and platform administration only.
  // Library management moved to its own Libraries tab (LibrariesPage.svelte);
  // a user's own sessions moved to the Account page. `me` is the session
  // principal (null when auth is disabled) and gates the admin-only panels
  // (users, roles, keys, service accounts, sessions, audit — all meaningless
  // with auth off, so they stay session-gated). `authDisabled`
  // (FILEARR_AUTH_ENABLED=false) is kept for panels that exist WITHOUT auth.
  //
  // P9: one section per sub-route (`#/admin/<sub>`, routes.ts SUBROUTES).
  // `sub` is the section App resolved and access.ts allows, so this page
  // never receives a forbidden one; each section mounts only its own panels.
  // Custom fields and exclusion presets moved here from Libraries (ruling 6).
  // The section h2 (id="sub-heading") renders in the same update as `sub`
  // changes: App focuses it after one tick().
  let {
    me = null,
    authDisabled = false,
    sub = null,
  }: { me?: AuthPrincipal | null; authDisabled?: boolean; sub?: Sub | null } = $props();
  const see = (panel: Parameters<typeof canSeePanel>[0]) => canSeePanel(panel, me, authDisabled);

  const navItems = $derived(
    allowedSubs("admin", me, authDisabled).map((s) => ({ value: s, label: SUB_LABELS[s], href: subHash("admin", s) })),
  );
</script>

<div class="mt-4">
  <div class="flex items-center gap-3">
    <h2 class="text-lg font-semibold">Admin</h2>
    <span class="text-sm text-muted">
      Access control, users, API keys, the security audit, custom fields, exclusion presets and import connections.
      Libraries and scans are on the
      <a class="underline hover:text-accent-text" href="#/libraries">Libraries</a> tab.
    </span>
  </div>

  <SubNav class="mt-4" label="Admin" current={sub ?? ""} items={navItems} />

  <!-- App.svelte only mounts this page for an admin (access.ts), and every
       panel is still checked against the same table. -->
  {#if sub}
    <!-- Each panel carries its own top margin (mt-6/mt-8) for when it follows
         another panel; the first one, directly under the section heading,
         takes the mt-4 the Jobs and Agents sections use instead, so the
         section does not open with a double gap. -->
    <section class="mt-6 [&>h2+section]:mt-4" aria-labelledby="sub-heading">
      <h2 id="sub-heading" tabindex="-1" class="text-lg font-semibold outline-none">{SUB_LABELS[sub]}</h2>
      {#if sub === "users"}
        {#if see("users")}<UsersPanel {me} />{/if}
      {:else if sub === "roles"}
        {#if see("roles")}<RolesPanel />{/if}
      {:else if sub === "access"}
        {#if see("rbac")}<RbacPanel />{/if}
      {:else if sub === "keys"}
        {#if see("llmKeys")}<LlmKeysPanel />{/if}
        {#if see("apiKeys")}<ApiKeysPanel />{/if}
        {#if see("serviceAccounts")}<ServiceAccountsPanel />{/if}
      {:else if sub === "auth"}
        {#if see("authProviders")}<AuthProvidersPanel />{/if}
      {:else if sub === "sessions"}
        {#if see("sessionsAdmin")}<SessionsPanel view="admin" />{/if}
      {:else if sub === "audit"}
        {#if see("audit")}<AuditPanel />{/if}
      {:else if sub === "fields"}
        {#if see("customFields")}<CustomFieldsPanel />{/if}
      {:else if sub === "presets"}
        {#if see("presets")}<PresetsPanel />{/if}
      {:else if sub === "imports"}
        {#if see("importConnections")}<ImportConnectionsPanel />{/if}
      {/if}
    </section>
  {/if}
</div>
