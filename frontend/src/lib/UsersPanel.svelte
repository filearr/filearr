<script lang="ts">
  import { cachedRoles, invalidateUsers } from "./configCache";
  import { fmtDateTime } from "./format";
  import { onMount } from "svelte";
  import {
    listUsers, createUser, updateUser, deleteUser,
    errorStatus, friendlyError, type AuthPrincipal, type RoleDef,
  } from "./api";
  import { refreshGate } from "./refreshGate";
  import { focusPanel, focusRowButton } from "./rowPanel";
  import {
    buildUserDetailsPatch, detailsDraft, resetPasswordError, withRow,
    type UserDetailsDraft, type UserDetailsErrors,
  } from "./userPayload";
  import { Alert, Badge, Button, DataTable, Field, Input, Select, confirm, toneForStatus } from "./ui";

  // P6-T12 user management (admin). Lists local + federated accounts with a
  // provider + kind badge, a role selector, a disable toggle, password reset and
  // delete. Federated (ldap/oidc/saml) accounts have no local password, so the
  // reset action is hidden for them. The details and password-reset editors
  // render below the table, keyed by the selected user.
  // P8 I7: role/disable edits are optimistic and revert on failure; the server
  // refuses (409 last_admin) anything that would leave no enabled admin, and
  // that reason shows beside the row. `me` marks the signed-in user's row.
  let { me = null }: { me?: AuthPrincipal | null } = $props();

  let loadError = $state("");
  let loading = $state(false);
  let users = $state<AuthPrincipal[]>([]);
  // Roles come from the server (builtins + operator-defined) — never hard-code.
  let roles = $state<RoleDef[]>([]);

  // Action errors, each shown next to the control that triggered it.
  let rowErrors = $state<Record<string, string>>({}); // by user id: role, enable/disable, delete
  let addError = $state("");
  let detailsError = $state("");
  let detailsFieldErrors = $state<UserDetailsErrors>({});
  let resetError = $state("");

  // create form
  let nuName = $state("");
  let nuPass = $state("");
  let nuRole = $state("user");
  let nuEmail = $state("");

  // per-user details editor (profile, email + session-timeout overrides)
  let openFor = $state<string | null>(null);
  let dDraft = $state<UserDetailsDraft>({ email: "", displayName: "", phone: "", idle: null, ttl: null });
  let dSaved = $state(false);

  // password reset
  let resetFor = $state<string | null>(null);
  let resetPass = $state("");
  let resetConfirm = $state("");

  // Below-table panels: ids for aria-controls and focus (see rowPanel.ts).
  const uid = $props.id();
  const detailsPanelId = (userId: string) => `${uid}-details-${userId}`;
  const resetPanelId = (userId: string) => `${uid}-reset-${userId}`;

  const detailsUser = $derived(openFor ? users.find((u) => u.id === openFor) ?? null : null);
  const resetUser = $derived(resetFor ? users.find((u) => u.id === resetFor) ?? null : null);
  const isMe = (u: AuthPrincipal) => !!me && me.id === u.id;

  const refresh = refreshGate(async () => {
    loadError = "";
    loading = true;
    try {
      users = await listUsers();
      invalidateUsers(); // every change here ends in this refresh
    } catch (e) {
      loadError = friendlyError(e);
    }
    try {
      roles = await cachedRoles();
    } catch {
      roles = [];
    }
    loading = false;
    if (roles.length && !roles.some((r) => r.name === nuRole)) nuRole = roles[0].name;
  });
  onMount(() => void refresh());

  function setRowError(id: string, text: string) {
    const { [id]: _drop, ...rest } = rowErrors;
    rowErrors = text ? { ...rest, [id]: text } : rest;
  }

  function openDetails(u: AuthPrincipal) {
    if (openFor === u.id) { openFor = null; return; }
    openFor = u.id;
    dSaved = false;
    detailsError = "";
    detailsFieldErrors = {};
    dDraft = detailsDraft(u);
    void focusPanel(detailsPanelId(u.id));
  }

  function toggleReset(u: AuthPrincipal) {
    resetFor = resetFor === u.id ? null : u.id;
    resetPass = "";
    resetConfirm = "";
    resetError = "";
    if (resetFor) void focusPanel(resetPanelId(u.id));
  }

  /** Close the reset editor from inside it; focus goes back to its row button. */
  function closeReset(u: AuthPrincipal) {
    resetFor = null;
    resetPass = "";
    resetConfirm = "";
    resetError = "";
    void focusRowButton("data-reset-for", u.id);
  }

  async function saveDetails(u: AuthPrincipal, e: Event) {
    e.preventDefault();
    detailsError = "";
    dSaved = false;
    const { patch, errors } = buildUserDetailsPatch(u, dDraft);
    detailsFieldErrors = errors;
    if (!patch) return;
    if (!Object.keys(patch).length) { dSaved = true; return; }
    try {
      const saved = await updateUser(u.id, patch);
      users = withRow(users, u.id, saved);
      dSaved = true;
      await refresh({ force: true });
    } catch (err) {
      detailsError = friendlyError(err, "save");
    }
  }

  async function addUser(e: Event) {
    e.preventDefault();
    addError = "";
    try {
      await createUser({
        username: nuName.trim(),
        password: nuPass,
        global_role: nuRole,
        email: nuEmail.trim() || null,
      });
      nuName = ""; nuPass = ""; nuEmail = "";
      nuRole = roles.some((r) => r.name === "user") ? "user" : (roles[0]?.name ?? "user");
      await refresh({ force: true });
    } catch (e) {
      addError = friendlyError(e);
    }
  }

  /** Apply `fields` to the row now, PATCH, and put the row back if the server
   *  says no (I7: the select/badge must not keep a rejected value). */
  async function optimistic(u: AuthPrincipal, fields: Partial<AuthPrincipal>, verb: string) {
    setRowError(u.id, "");
    const before: Partial<AuthPrincipal> = {};
    for (const k of Object.keys(fields) as (keyof AuthPrincipal)[]) (before as Record<string, unknown>)[k] = u[k];
    users = withRow(users, u.id, fields);
    try {
      await updateUser(u.id, fields as Parameters<typeof updateUser>[1]);
    } catch (e) {
      users = withRow(users, u.id, before);
      setRowError(u.id, friendlyError(e, verb));
    }
    await refresh({ force: true });
  }

  async function setRole(u: AuthPrincipal, role: string, select: HTMLSelectElement) {
    if (role === u.global_role) return;
    if (isMe(u)) {
      const ok = await confirm({
        title: `Change your own role to "${role}"?`,
        message: "You are signed out everywhere, and you may lose access to this page.",
        confirmLabel: "Change my role",
        tone: "danger",
      });
      // The <select> already shows the new value; put it back.
      if (!ok) { select.value = u.global_role; return; }
    }
    await optimistic(u, { global_role: role }, "change this role");
  }

  async function toggleDisabled(u: AuthPrincipal) {
    if (isMe(u) && !u.disabled) {
      const ok = await confirm({
        title: "Disable your own account?",
        message: "You are signed out at once and cannot sign back in until another admin enables you.",
        confirmLabel: "Disable me",
        tone: "danger",
      });
      if (!ok) return;
    }
    await optimistic(u, { disabled: !u.disabled }, u.disabled ? "enable this user" : "disable this user");
  }

  async function doReset(u: AuthPrincipal, e: Event) {
    e.preventDefault();
    resetError = resetPasswordError(resetPass, resetConfirm);
    if (resetError) return;
    try {
      await updateUser(u.id, { password: resetPass });
      closeReset(u);
    } catch (e) {
      resetError = friendlyError(e);
    }
  }

  async function remove(u: AuthPrincipal) {
    const ok = await confirm({
      title: isMe(u) ? "Delete your own account?" : `Delete user "${u.username}"?`,
      message: isMe(u) ? "You are signed out at once. This cannot be undone." : "This cannot be undone.",
      confirmLabel: isMe(u) ? "Delete me" : "Delete user",
      tone: "danger",
    });
    if (!ok) return;
    setRowError(u.id, "");
    try {
      await deleteUser(u.id);
      if (openFor === u.id) openFor = null;
      if (resetFor === u.id) resetFor = null;
    } catch (e) {
      // 404: already deleted elsewhere — the outcome asked for.
      if (errorStatus(e) !== 404) setRowError(u.id, friendlyError(e, "delete this user"));
    }
    await refresh({ force: true });
  }

  function providerBadge(p: string | undefined): string {
    return p && p !== "local" ? p.toUpperCase() : "local";
  }
  const isLocal = (u: AuthPrincipal) => !u.auth_provider || u.auth_provider === "local";
</script>

{#snippet userCell(u: AuthPrincipal)}
  {#if u.display_name}
    <span class="font-medium">{u.display_name}</span>{#if isMe(u)} <span class="text-xs text-muted">(you)</span>{/if}
    <div class="text-xs text-muted">{u.username}{#if u.email} · {u.email}{/if}</div>
  {:else}
    <span class="font-medium">{u.username}</span>{#if isMe(u)} <span class="text-xs text-muted">(you)</span>{/if}
    {#if u.email}<span class="ml-1 text-xs text-muted">{u.email}</span>{/if}
  {/if}
{/snippet}

{#snippet sourceCell(u: AuthPrincipal)}
  <Badge>{providerBadge(u.auth_provider)}</Badge>
  {#if u.kind && u.kind !== "user"}<Badge tone="accent" class="ml-1">{u.kind}</Badge>{/if}
{/snippet}

{#snippet roleCell(u: AuthPrincipal)}
  <Select size="sm" aria-label="Role for {u.username}" value={u.global_role}
    onchange={(e) => setRole(u, e.currentTarget.value, e.currentTarget)}>
    {#each roles as r (r.name)}
      <option value={r.name}>{r.display_name || r.name}</option>
    {/each}
    {#if !roles.some((r) => r.name === u.global_role)}
      <option value={u.global_role}>{u.global_role}</option>
    {/if}
  </Select>
{/snippet}

{#snippet statusCell(u: AuthPrincipal)}
  {@const status = u.disabled ? "disabled" : "active"}
  <Badge tone={toneForStatus(status)}>{status}</Badge>
{/snippet}

{#snippet actionsCell(u: AuthPrincipal)}
  <div class="flex flex-wrap justify-end gap-1">
    <Button size="sm" variant="ghost" title="Profile and session-timeout overrides"
      aria-label="Profile and session-timeout overrides for {u.username}"
      aria-expanded={openFor === u.id}
      aria-controls={openFor === u.id ? detailsPanelId(u.id) : undefined}
      data-details-for={u.id}
      onclick={() => openDetails(u)}>{openFor === u.id ? "close" : "…"}</Button>
    <Button size="sm" variant="ghost" onclick={() => toggleDisabled(u)}>
      {u.disabled ? "enable" : "disable"}
    </Button>
    {#if isLocal(u)}
      <Button size="sm" variant="ghost" aria-expanded={resetFor === u.id}
        aria-controls={resetFor === u.id ? resetPanelId(u.id) : undefined}
        data-reset-for={u.id}
        onclick={() => toggleReset(u)}>
        reset password
      </Button>
    {/if}
    <Button size="sm" variant="danger" onclick={() => remove(u)}>delete</Button>
  </div>
  {#if rowErrors[u.id]}
    <Alert tone="danger" class="mt-1 text-left" onDismiss={() => setRowError(u.id, "")}>{rowErrors[u.id]}</Alert>
  {/if}
{/snippet}

<section class="mt-8">
  <p class="text-xs text-muted">
    Local and federated accounts. Roles are defined in the Roles panel; changing a
    user's role signs them out everywhere. Federated accounts sign in through
    their identity provider.
  </p>

  <!-- reserve: phone cards are tall; hold a screenful so the add-user form
       below does not drop out of view when the rows arrive (CLS). -->
  <DataTable
    class="mt-3"
    reserve="min-h-[32rem] md:min-h-0"
    caption="Users"
    captionHidden
    columns={[
      { key: "username", label: "User", cell: userCell },
      { key: "auth_provider", label: "Source", cell: sourceCell },
      { key: "global_role", label: "Role", cell: roleCell },
      { key: "disabled", label: "Status", cell: statusCell },
      { key: "actions", label: "Actions", align: "right", cell: actionsCell },
    ]}
    rows={users}
    rowKey={(u) => u.id}
    {loading}
    error={loadError || null}
    onRetry={() => void refresh({ force: true })}
    emptyMessage="No users yet. Add one with the form below."
  />

  {#if resetUser}
    {#key resetUser.id}
      <form onsubmit={(e) => doReset(resetUser, e)}
        id={resetPanelId(resetUser.id)} tabindex="-1" aria-labelledby="{resetPanelId(resetUser.id)}-heading"
        class="mt-3 rounded-control border border-border bg-surface-2 p-3">
        <h3 id="{resetPanelId(resetUser.id)}-heading" class="text-sm font-semibold">Reset password: {resetUser.username}</h3>
        <div class="mt-2 flex flex-wrap items-end gap-2">
          <Field label="New password (min 8)" class="w-64">
            <Input type="password" autocomplete="new-password" bind:value={resetPass} />
          </Field>
          <Field label="Confirm new password" class="w-64">
            <Input type="password" autocomplete="new-password" bind:value={resetConfirm} />
          </Field>
          <Button type="submit" variant="primary" disabled={resetPass.length < 8 || !resetConfirm}>save</Button>
          <Button variant="secondary" onclick={() => closeReset(resetUser)}>cancel</Button>
        </div>
        {#if resetError}
          <Alert tone="danger" class="mt-2" onDismiss={() => (resetError = "")}>{resetError}</Alert>
        {/if}
      </form>
    {/key}
  {/if}

  {#if detailsUser}
    {#key detailsUser.id}
      {@const u = detailsUser}
      <section id={detailsPanelId(u.id)} tabindex="-1" aria-labelledby="{detailsPanelId(u.id)}-heading"
        class="mt-3 rounded-control border border-border bg-surface-2 p-3">
        <h3 id="{detailsPanelId(u.id)}-heading" class="text-sm font-semibold">Details: {u.display_name || u.username}</h3>
        <form onsubmit={(e) => saveDetails(u, e)} class="mt-2 flex flex-wrap items-end gap-2">
          <Field label="Display name"><Input bind:value={dDraft.displayName} /></Field>
          <Field label="Email" error={detailsFieldErrors.email}>
            <Input type="email" autocomplete="off" bind:value={dDraft.email} />
          </Field>
          <Field label="Phone"><Input bind:value={dDraft.phone} /></Field>
          <Field label="Idle timeout (h)" class="w-28" error={detailsFieldErrors.idle}>
            <Input type="number" min="0" step="any" placeholder="global" bind:value={dDraft.idle} />
          </Field>
          <Field label="Absolute lifetime (h)" class="w-36" error={detailsFieldErrors.ttl}>
            <Input type="number" min="0" step="any" placeholder="global" bind:value={dDraft.ttl} />
          </Field>
          <Button type="submit" variant="primary">Save</Button>
          {#if dSaved}<span class="text-xs text-ok" role="status">saved</span>{/if}
          {#if detailsError}
            <Alert tone="danger" class="basis-full" onDismiss={() => (detailsError = "")}>{detailsError}</Alert>
          {/if}
          <p class="basis-full text-xs text-muted">
            Timeouts override the global setting for this user only — blank or 0
            clears the override (uses global). Idle changes apply live; the absolute
            lifetime applies to new sessions.
            {#if !isLocal(u)}
              Federated account: display name may be re-synced by the identity provider.
            {/if}
          </p>
        </form>
        {#if !isLocal(u)}
          {@const prof = (u.external_profile ?? {}) as Record<string, unknown>}
          {@const groups = Array.isArray(prof.groups) ? (prof.groups as string[]) : []}
          <div class="mt-3 border-t border-border pt-2">
            <div class="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">Identity source ({u.auth_provider})</div>
            <dl class="grid grid-cols-[9rem_1fr] gap-x-3 gap-y-0.5 text-xs">
              {#if u.external_issuer}<dt class="text-muted">Server / issuer</dt><dd class="font-mono break-all">{u.external_issuer}</dd>{/if}
              {#if u.external_subject}<dt class="text-muted">Stable subject</dt><dd class="font-mono break-all">{u.external_subject}</dd>{/if}
              {#if prof.dn}<dt class="text-muted">Distinguished name</dt><dd class="font-mono break-all">{prof.dn}</dd>{/if}
              {#if prof.upn}<dt class="text-muted">UPN</dt><dd class="font-mono break-all">{prof.upn}</dd>{/if}
              {#if prof.netbios}<dt class="text-muted">NetBIOS name</dt><dd class="font-mono break-all">{prof.netbios}</dd>{/if}
              {#if prof.sam}<dt class="text-muted">Account name</dt><dd class="font-mono break-all">{prof.sam}</dd>{/if}
              {#if prof.mapped_role}<dt class="text-muted">Role from directory</dt><dd>{prof.mapped_role} <span class="text-muted">(re-applied at every login — a manual role change lasts until then)</span></dd>{/if}
              {#if u.last_login_at}<dt class="text-muted">Last login</dt><dd>{fmtDateTime(u.last_login_at)}</dd>{/if}
              {#if groups.length}
                <dt class="text-muted">Directory groups</dt>
                <dd class="flex flex-wrap gap-1">
                  {#each groups as g (g)}<Badge>{g}</Badge>{/each}
                </dd>
              {/if}
            </dl>
          </div>
        {/if}
      </section>
    {/key}
  {/if}

  <form onsubmit={addUser} class="mt-4 flex flex-wrap items-end gap-2">
    <Field label="Username" required><Input bind:value={nuName} autocomplete="off" /></Field>
    <Field label="Password (min 8)" required>
      <Input type="password" autocomplete="new-password" bind:value={nuPass} minlength={8} />
    </Field>
    <Field label="Email (optional)"><Input bind:value={nuEmail} /></Field>
    <Field label="Role">
      <Select bind:value={nuRole}>
        {#each roles as r (r.name)}
          <option value={r.name}>{r.display_name || r.name}</option>
        {:else}
          <option value="user">user</option>
        {/each}
      </Select>
    </Field>
    <Button type="submit" variant="primary"
      disabled={nuName.trim().length === 0 || nuPass.length < 8}>Add user</Button>
  </form>
  {#if addError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (addError = "")}>{addError}</Alert>
  {/if}
</section>
