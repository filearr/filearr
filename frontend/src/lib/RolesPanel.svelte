<script lang="ts">
  import { invalidateRoles } from "./configCache";
  import { createRawSnippet, onMount, type Snippet } from "svelte";
  import RoleForm from "./RoleForm.svelte";
  import {
    listRoles, compareRoles, deleteRole, errorStatus, friendlyError,
    type RoleDef, type RoleCompare,
  } from "./api";
  import { refreshGate } from "./refreshGate";
  import { Alert, Badge, Button, DataTable, confirm } from "./ui";

  // Roles admin panel (2026-08-16): list/create/edit/delete roles and a
  // side-by-side comparison matrix. Roles carry coarse API scopes plus a
  // "ceiling" of RBAC actions that path grants may hand out; a role with the
  // admin scope bypasses path grants entirely.
  let loadError = $state("");
  let loading = $state(false);
  // Delete failures, keyed by role name, shown beside that row's button.
  let rowErrors = $state<Record<string, string>>({});
  let roles = $state<RoleDef[]>([]);
  let cmp = $state<RoleCompare | null>(null);
  let showCompare = $state(false);
  // null = closed, "new" = create form, otherwise the role name being edited
  let editing = $state<string | "new" | null>(null);

  // One refresh at a time; an action's forced refresh runs after it (P8).
  const refresh = refreshGate(async () => {
    loadError = "";
    loading = true;
    try {
      [roles, cmp] = await Promise.all([listRoles(), compareRoles()]);
      invalidateRoles(); // every change here ends in this refresh
    } catch (e) {
      loadError = friendlyError(e);
    }
    loading = false;
  });
  onMount(() => void refresh());

  const editRole = $derived(editing && editing !== "new" ? roles.find((r) => r.name === editing) ?? null : null);

  // M11: only builtins are blocked client-side. The per-row user count can be
  // stale after a user edit, so "in use" is the server's call (409
  // role_in_use, a fresh count) and its message shows beside the row.
  function deleteReason(r: RoleDef): string {
    return r.builtin ? "Builtin roles cannot be deleted" : "";
  }
  function setRowError(name: string, text: string) {
    const { [name]: _drop, ...rest } = rowErrors;
    rowErrors = text ? { ...rest, [name]: text } : rest;
  }
  async function remove(r: RoleDef) {
    const ok = await confirm({
      title: `Delete role "${r.display_name || r.name}"?`,
      message: r.users > 0
        ? `${r.users} user${r.users === 1 ? " was" : "s were"} on it at the last refresh — the server refuses while anyone still is.`
        : undefined,
      confirmLabel: "Delete role",
      tone: "danger",
    });
    if (!ok) return;
    setRowError(r.name, "");
    try {
      await deleteRole(r.name);
      if (editing === r.name) editing = null;
    } catch (e) {
      // 404: already deleted elsewhere — the outcome asked for.
      if (errorStatus(e) !== 404) setRowError(r.name, friendlyError(e, "delete this role"));
    }
    await refresh({ force: true });
  }
  function onFormDone() { editing = null; void refresh({ force: true }); }

  const cell = (role: string, key: string) => !!cmp?.matrix?.[role]?.[key];

  // Comparison matrix rows: the role's description (and bypass note) first,
  // one row per scope, one per action, then the full user list. Each role is
  // a column (key `role:<name>`, so no role name can collide with the
  // Permission column) rendered by that role's cell snippet.
  type MatrixRow = { key: string; kind: "about" | "scope" | "action" | "users"; name: string; help: string };
  const matrixRows = $derived<MatrixRow[]>(
    cmp
      ? [
          { key: "about", kind: "about" as const, name: "About", help: "" },
          ...cmp.scopes.map((s) => ({ key: `scope:${s}`, kind: "scope" as const, name: s, help: cmp?.scope_help?.[s] ?? "" })),
          ...cmp.actions.map((a) => ({ key: `action:${a}`, kind: "action" as const, name: a, help: cmp?.action_help?.[a] ?? "" })),
          { key: "users", kind: "users" as const, name: "Users", help: "" },
        ]
      : [],
  );
  /** Every user holding the role, untruncated (the cell wraps). */
  function userList(role: string): string {
    const names = cmp?.users_by_role?.[role] ?? [];
    return names.length === 0 ? "—" : names.join(", ");
  }
  function aboutText(r: RoleDef): string {
    const parts = [r.description, r.bypass ? "Admin scope: bypasses path grants." : ""].filter(Boolean);
    return parts.length ? parts.join(" ") : "—";
  }

  // Fills one matrix cell with DOM text nodes (never HTML), so role and user
  // names cannot inject markup. ✓/— are hidden from screen readers in favour
  // of "Yes"/"No".
  function fillMatrixCell(node: Element, row: MatrixRow, r: RoleDef) {
    if (row.kind === "users" || row.kind === "about") {
      node.className = "text-xs text-muted";
      node.textContent = row.kind === "users" ? userList(r.name) : aboutText(r);
      return;
    }
    const yes = cell(r.name, row.key);
    const glyph = document.createElement("span");
    glyph.setAttribute("aria-hidden", "true");
    glyph.className = yes ? "text-ok" : "text-muted";
    glyph.textContent = yes ? "✓" : "—";
    const sr = document.createElement("span");
    sr.className = "sr-only";
    sr.textContent = yes ? "Yes" : "No";
    node.className = "";
    node.replaceChildren(glyph, sr);
  }
  // One cell snippet per role: DataTable cell snippets receive only the row,
  // so the role is closed over here.
  const roleCells = $derived(
    new Map<string, Snippet<[MatrixRow]>>(
      (cmp?.roles ?? []).map((r) => [
        r.name,
        createRawSnippet((row: () => MatrixRow) => ({
          render: () => "<span></span>",
          setup: (node) => {
            $effect(() => fillMatrixCell(node, row(), r));
          },
        })),
      ]),
    ),
  );
</script>

{#snippet roleNameCell(r: RoleDef)}
  <span class="font-medium">{r.display_name || r.name}</span>
  <span class="ml-1 font-mono text-xs text-muted">{r.name}</span>
  {#if r.builtin}<Badge class="ml-1">builtin</Badge>{/if}
  {#if r.bypass}
    <span title="Has the admin scope: path grants and the ceiling are not consulted"><Badge tone="warn" class="ml-1">bypasses path grants</Badge></span>
  {/if}
  {#if r.description}<div class="text-xs text-muted">{r.description}</div>{/if}
{/snippet}

{#snippet scopesCell(r: RoleDef)}
  {#each r.scopes as s (s)}
    <Badge tone="accent" class="mr-1 font-mono">{s}</Badge>
  {:else}<span class="text-xs text-muted">none</span>{/each}
{/snippet}

{#snippet ceilingCell(r: RoleDef)}
  <span title={r.ceiling_actions.join(", ")}>
    {#if r.bypass}<span class="text-xs text-muted">n/a</span>
    {:else}{r.ceiling_actions.length} action{r.ceiling_actions.length === 1 ? "" : "s"}{/if}
  </span>
{/snippet}

{#snippet roleActionsCell(r: RoleDef)}
  <div class="flex justify-end gap-1 whitespace-nowrap">
    <Button size="sm" variant="ghost" aria-expanded={editing === r.name}
      onclick={() => (editing = editing === r.name ? null : r.name)}>
      {editing === r.name ? "close" : "edit"}
    </Button>
    <Button size="sm" variant="danger" disabled={!!deleteReason(r)} title={deleteReason(r)}
      onclick={() => remove(r)}>delete</Button>
  </div>
  {#if rowErrors[r.name]}
    <Alert tone="danger" class="mt-1 text-left" onDismiss={() => setRowError(r.name, "")}>{rowErrors[r.name]}</Alert>
  {/if}
{/snippet}

{#snippet permissionCell(row: MatrixRow)}
  {#if row.kind === "users" || row.kind === "about"}
    <span class="font-medium">{row.name}</span>
  {:else}
    <span title={row.help}><span class="text-xs text-muted">{row.kind}</span> <span class="font-mono">{row.name}</span></span>
  {/if}
{/snippet}

<section class="mt-8">
  <div class="flex flex-wrap items-center gap-2">
    <Button class="ml-auto" aria-expanded={showCompare} onclick={() => (showCompare = !showCompare)}>
      {showCompare ? "Hide comparison" : "Compare roles"}
    </Button>
    <Button variant="primary" aria-expanded={editing === "new"}
      onclick={() => (editing = editing === "new" ? null : "new")}>New role</Button>
  </div>
  <p class="text-xs text-muted">
    A role bundles coarse API scopes (read / write / admin) with a ceiling of
    path-grant actions. Path grants narrow a user within the ceiling and never
    widen it; a role with the admin scope bypasses path grants entirely.
    Changing a user's role signs that user out everywhere.
  </p>

  <DataTable
    class="mt-3"
    caption="Roles"
    captionHidden
    columns={[
      { key: "name", label: "Role", cell: roleNameCell },
      { key: "scopes", label: "Scopes", cell: scopesCell },
      { key: "ceiling_actions", label: "Ceiling", cell: ceilingCell },
      { key: "users", label: "Users" },
      { key: "actions", label: "Actions", align: "right", cell: roleActionsCell },
    ]}
    rows={roles}
    rowKey={(r) => r.name}
    {loading}
    error={loadError || null}
    onRetry={() => void refresh({ force: true })}
    emptyMessage="No roles yet. Create one with New role."
  />

  {#if editing === "new"}
    <RoleForm {roles} meta={cmp} onDone={onFormDone} onCancel={() => (editing = null)} />
  {:else if editRole}
    {#key editRole.name}
      <RoleForm role={editRole} {roles} meta={cmp} onDone={onFormDone} onCancel={() => (editing = null)} />
    {/key}
  {/if}

  {#if showCompare && cmp}
    <div class="mt-4 rounded-control border border-border p-3">
      <h3 class="text-sm font-semibold">Role comparison</h3>
      <p class="text-xs text-muted">
        Pick the leftmost column that has every ✓ the person needs. Hover a row
        label for what it means.
      </p>
      <DataTable
        class="mt-2"
        caption="Role comparison"
        captionHidden
        columns={[
          { key: "permission", label: "Permission", cell: permissionCell },
          ...cmp.roles.map((r) => ({ key: `role:${r.name}`, label: r.display_name || r.name, cell: roleCells.get(r.name) })),
        ]}
        rows={matrixRows}
        rowKey={(row) => row.key}
      />
    </div>
  {/if}
</section>
