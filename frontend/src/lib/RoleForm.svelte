<script lang="ts">
  import { untrack } from "svelte";
  import { createRole, patchRole, type RoleDef, type RoleCompare } from "./api";
  import { KEY_SCOPES, impliedBy, toggleScope as toggleScopeIn } from "./keyScopes";
  import {
    buildRoleCreate,
    buildRolePatch,
    builtinEditWarning,
    ceilingWarning,
    cloneInto,
    draftFromRole,
    newRoleDraft,
    roleServerErrors,
    type RoleFieldErrors,
  } from "./rolePayload";
  import { Alert, Button, Checkbox, Field, Input, Select, StateBlock } from "./ui";

  // Create/edit form for a role. Mirrors the server's scope normalisation live
  // (write => read, admin => read+write) so what the operator sees is what gets
  // stored. Builtin "admin" cannot lose the admin scope (server 409s anyway).
  // I8: "Clone permissions from" copies into the draft here; the body then
  // carries the edited permissions and never `clone_from` (rolePayload.ts).
  let {
    role = null,
    roles = [],
    meta = null,
    onDone,
    onCancel,
  }: {
    role?: RoleDef | null;
    roles?: RoleDef[];
    meta?: RoleCompare | null;
    onDone: () => void;
    onCancel: () => void;
  } = $props();

  const isEdit = $derived(role !== null);
  const lockAdmin = $derived(!!role && role.builtin && role.name === "admin");

  // Initial values only — RolesPanel re-keys this component per role.
  let draft = $state(untrack(() => (role ? draftFromRole(role) : newRoleDraft())));
  let cloneFrom = $state("");
  let error = $state("");
  let fieldErrors = $state<RoleFieldErrors>({});
  let busy = $state(false);

  const actionList = $derived(meta?.actions ?? []);
  const isAdminScope = $derived(draft.scopes.includes("admin"));
  const emptyCeiling = $derived(ceilingWarning(draft));
  const builtinWarning = $derived(role ? builtinEditWarning(role) : "");

  function toggleScope(s: (typeof KEY_SCOPES)[number]) {
    if (lockAdmin && s === "admin") return;
    draft.scopes = toggleScopeIn(draft.scopes, s, !draft.scopes.includes(s));
  }
  function toggleAction(a: string) {
    draft.actions = draft.actions.includes(a) ? draft.actions.filter((x) => x !== a) : [...draft.actions, a];
  }
  function applyClone() {
    const src = roles.find((r) => r.name === cloneFrom);
    if (src) draft = cloneInto(draft, src);
  }

  async function submit(e: Event) {
    e.preventDefault();
    error = "";
    fieldErrors = {};
    busy = true;
    try {
      if (role) {
        const body = buildRolePatch(role, draft);
        if (Object.keys(body).length) await patchRole(role.name, body);
      } else {
        await createRole(buildRoleCreate(draft));
      }
      onDone();
    } catch (err) {
      const r = roleServerErrors(err);
      fieldErrors = r.fields;
      error = r.message ?? "";
    } finally {
      busy = false;
    }
  }
</script>

<form onsubmit={submit} class="mt-3 rounded-control border border-border bg-surface-2 p-3 text-sm">
  <h3 class="font-medium">{isEdit ? `Edit role: ${role?.display_name || role?.name}` : "New role"}</h3>
  {#if builtinWarning}
    <Alert tone="warn" class="mt-2">{builtinWarning}</Alert>
  {/if}

  <div class="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-3">
    {#if !isEdit}
      <Field label="Name (slug, a-z 0-9 _ -)" required error={fieldErrors.name}>
        <Input class="font-mono" bind:value={draft.name} pattern={"[a-z0-9][a-z0-9_\\-]{1,31}"} placeholder="e.g. curator" />
      </Field>
    {/if}
    <Field label="Display name" required error={fieldErrors.display_name}><Input bind:value={draft.displayName} /></Field>
    <Field label="Description" error={fieldErrors.description}><Input bind:value={draft.description} /></Field>
    {#if !isEdit}
      <Field label="Clone permissions from">
        <Select bind:value={cloneFrom} onchange={applyClone}>
          <option value="">— none —</option>
          {#each roles as r (r.name)}<option value={r.name}>{r.display_name || r.name}</option>{/each}
        </Select>
      </Field>
    {/if}
  </div>

  <h4 class="mt-3 text-xs font-semibold uppercase text-slate-600 dark:text-slate-400">API scopes</h4>
  <div class="mt-1 grid grid-cols-1 gap-2 sm:grid-cols-3">
    {#each KEY_SCOPES as s (s)}
      {@const by = impliedBy(s, draft.scopes)}
      <div class="rounded-control border border-border p-2"
        title={lockAdmin && s === "admin" ? "The builtin admin role must keep the admin scope" : by ? `Implied by ${by}` : ""}>
        <Checkbox
          label={by ? `${s} (implied by ${by})` : s}
          description={meta?.scope_help?.[s] ?? ""}
          checked={draft.scopes.includes(s)}
          disabled={(lockAdmin && s === "admin") || by !== null}
          onchange={() => toggleScope(s)} />
      </div>
    {/each}
  </div>
  <p class="mt-1 text-xs text-slate-500">
    write implies read; admin implies everything. A role with the admin scope
    <strong>bypasses path grants entirely</strong>.
  </p>

  <h4 class="mt-3 text-xs font-semibold uppercase text-slate-600 dark:text-slate-400">Ceiling actions</h4>
  <p class="text-xs text-slate-500">
    The ceiling is the maximum a path grant can hand this role — grants narrow it,
    never widen it (admin bypasses the ceiling).
  </p>
  {#if isAdminScope}
    <p class="mt-1 text-xs text-warn">This role has the admin scope, so the ceiling is not consulted.</p>
  {:else if emptyCeiling}
    <Alert tone="warn" class="mt-1">{emptyCeiling}</Alert>
  {/if}
  <div class="mt-1 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
    {#each actionList as a (a)}
      <div class="rounded-control border border-border p-2">
        <Checkbox
          label={a}
          description={meta?.action_help?.[a] ?? ""}
          checked={draft.actions.includes(a)}
          onchange={() => toggleAction(a)} />
      </div>
    {:else}
      <StateBlock state="empty" compact class="col-span-full" message="No actions published by the server. Check that the server is up to date." />
    {/each}
  </div>

  <div class="mt-3 flex gap-2">
    <Button type="submit" variant="primary" disabled={busy || !draft.displayName.trim() || (!isEdit && !draft.name.trim())}>
      {isEdit ? "Save changes" : "Create role"}
    </Button>
    <Button variant="secondary" onclick={onCancel}>Cancel</Button>
  </div>
  {#if error}
    <Alert tone="danger" class="mt-2" onDismiss={() => (error = "")}>{error}</Alert>
  {/if}
</form>
