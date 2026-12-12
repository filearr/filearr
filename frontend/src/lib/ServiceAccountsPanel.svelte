<script lang="ts">
  import { onMount } from "svelte";
  import { fmtDateTime } from "./format";
  // P6-T10: service accounts -- the non-human principals that own API keys.
  // M9: the list lives in the shared store (one GET with the key panels).
  import {
    createServiceAccount,
    patchServiceAccount,
    deleteServiceAccount,
    friendlyError,
    type ServiceAccountOut,
  } from "./api";
  import { isAlreadyGone } from "./keyMint";
  import {
    dropServiceAccount,
    loadServiceAccounts,
    refreshServiceAccounts,
    serviceAccounts,
    upsertServiceAccount,
  } from "./serviceAccounts.svelte";
  import { Alert, Badge, Button, DataTable, Field, Input, confirm, toneForStatus } from "./ui";

  let createError = $state("");
  let rowError = $state(""); // rename / enable-disable / delete
  let newName = $state("");
  let newDesc = $state("");
  let editing = $state<string | null>(null);
  let editName = $state("");
  let editDesc = $state("");

  onMount(() => {
    void loadServiceAccounts();
  });

  async function create(e: SubmitEvent) {
    e.preventDefault();
    createError = "";
    try {
      upsertServiceAccount(await createServiceAccount({ name: newName.trim(), description: newDesc.trim() || null }));
      newName = ""; newDesc = "";
    } catch (e2) {
      createError = friendlyError(e2, "create the service account");
    } finally {
      await refreshServiceAccounts();
    }
  }
  async function toggle(a: ServiceAccountOut) {
    const n = a.key_count + a.llm_key_count;
    const ok = await confirm(
      a.disabled
        ? { title: `Enable "${a.name}"?`, message: `Its ${n} key(s) start working again.`, confirmLabel: "Enable" }
        : {
            title: `Disable "${a.name}"?`,
            message: `Every key it owns (${n}) is refused from the next request on. Reversible.`,
            confirmLabel: "Disable",
            tone: "danger",
          },
    );
    if (!ok) return;
    rowError = "";
    try {
      upsertServiceAccount(await patchServiceAccount(a.id, { disabled: !a.disabled }));
    } catch (e2) {
      rowError = friendlyError(e2, "update the service account");
    } finally {
      await refreshServiceAccounts();
    }
  }
  async function saveEdit(a: ServiceAccountOut) {
    rowError = "";
    try {
      upsertServiceAccount(await patchServiceAccount(a.id, { name: editName.trim(), description: editDesc.trim() || null }));
      editing = null;
    } catch (e2) {
      rowError = friendlyError(e2, "rename the service account");
    } finally {
      await refreshServiceAccounts();
    }
  }
  async function remove(a: ServiceAccountOut) {
    const n = a.key_count + a.llm_key_count;
    const ok = await confirm({
      title: `Delete "${a.name}"?`,
      message: n ? `This REVOKES its ${n} key(s) permanently.` : undefined,
      confirmLabel: "Delete",
      tone: "danger",
    });
    if (!ok) return;
    rowError = "";
    try {
      await deleteServiceAccount(a.id);
      dropServiceAccount(a.id);
    } catch (e2) {
      // Already deleted elsewhere: the outcome the operator asked for.
      if (isAlreadyGone(e2)) dropServiceAccount(a.id);
      else rowError = friendlyError(e2, "delete the service account");
    } finally {
      await refreshServiceAccounts();
    }
  }
  function fmt(iso: string | null): string {
    return iso ? fmtDateTime(iso) : "—";
  }
</script>

{#snippet accountCell(a: ServiceAccountOut)}
  {#if editing === a.id}
    <div class="flex w-72 flex-col items-start gap-1">
      <Input size="sm" aria-label="Name" bind:value={editName} />
      <Input size="sm" aria-label="Description" bind:value={editDesc} placeholder="description" />
      <div class="flex gap-1">
        <Button size="sm" variant="primary" onclick={() => saveEdit(a)}>save</Button>
        <Button size="sm" variant="ghost" onclick={() => (editing = null)}>cancel</Button>
      </div>
    </div>
  {:else}
    <div class="font-medium">{a.name}</div>
    {#if a.description}<div class="text-xs text-muted">{a.description}</div>{/if}
  {/if}
{/snippet}
{#snippet keysCell(a: ServiceAccountOut)}<span class="tabular-nums">{a.key_count}</span>{/snippet}
{#snippet llmKeysCell(a: ServiceAccountOut)}<span class="tabular-nums">{a.llm_key_count}</span>{/snippet}
{#snippet lastUsedCell(a: ServiceAccountOut)}{fmt(a.last_used_at)}{/snippet}
{#snippet statusCell(a: ServiceAccountOut)}
  {@const status = a.disabled ? "disabled" : "active"}
  <Badge tone={toneForStatus(status)}>{status}</Badge>
{/snippet}
{#snippet actionsCell(a: ServiceAccountOut)}
  <div class="flex justify-end gap-1 whitespace-nowrap">
    <Button size="sm" variant="ghost" onclick={() => { editing = a.id; editName = a.name; editDesc = a.description ?? ""; }}>rename</Button>
    <Button size="sm" variant="ghost" onclick={() => toggle(a)}>{a.disabled ? "enable" : "disable"}</Button>
    <Button size="sm" variant="danger" onclick={() => remove(a)}>delete</Button>
  </div>
{/snippet}

<section class="mt-8">
  <h3 class="text-lg font-semibold">Service accounts</h3>
  <p class="mt-1 text-sm text-muted">
    Non-human identities that own API keys (and LLM access keys). One per
    integration — <em>sonarr</em>, <em>grafana</em>, <em>backup-script</em> — so
    a compromised or retired integration is one switch: <strong>disable</strong>
    refuses every key it owns immediately, <strong>delete</strong> revokes them.
    Keys minted before service accounts existed sit under
    <em>Pre-existing keys</em>.
  </p>
  <form class="mt-3 flex flex-wrap items-end gap-2" onsubmit={create}>
    <Field label="Name" required><Input bind:value={newName} placeholder="grafana" /></Field>
    <Field label="Description (optional)" class="w-72">
      <Input bind:value={newDesc} placeholder="dashboards on the ops box" />
    </Field>
    <Button type="submit" variant="primary">Create</Button>
  </form>
  {#if createError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (createError = "")}>{createError}</Alert>
  {/if}
  <!-- A floor on the table from md while it loads (CLS): about one row. -->
  <DataTable
    class="mt-3 {serviceAccounts.loaded || serviceAccounts.error ? '' : 'md:min-h-32 lg:min-h-22'}"
    caption="Service accounts"
    captionHidden
    columns={[
      { key: "name", label: "Account", cell: accountCell },
      { key: "key_count", label: "Keys", cell: keysCell },
      { key: "llm_key_count", label: "LLM keys", cell: llmKeysCell },
      { key: "last_used_at", label: "Last used", cell: lastUsedCell },
      { key: "disabled", label: "Status", cell: statusCell },
      { key: "actions", label: "Actions", align: "right", cell: actionsCell },
    ]}
    rows={serviceAccounts.rows}
    rowKey={(a) => a.id}
    loading={!serviceAccounts.loaded && !serviceAccounts.error}
    error={serviceAccounts.error || null}
    onRetry={refreshServiceAccounts}
    emptyMessage="No service accounts yet — create one above, or from the API keys form."
  />
  {#if rowError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (rowError = "")}>{rowError}</Alert>
  {/if}
</section>
