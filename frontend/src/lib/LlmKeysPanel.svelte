<script lang="ts">
  import { cachedLibraries } from "./configCache";
  import { fmtDateTime } from "./format";
  // LLM API keys (M1): mint role-scoped keys for LLM tool clients (OpenWebUI,
  // Ollama loops, MCP). The key material is shown exactly once at mint time;
  // the panel also surfaces the per-key system-prompt / capabilities URLs.
  import { onDestroy, onMount } from "svelte";
  import FolderPicker from "./FolderPicker.svelte";
  import {
    createServiceAccount,
    listLlmKeys,
    listLlmRoles,
    mintLlmKey,
    revokeLlmKey,
    friendlyError,
    type Library,
    type LlmKey,
    type LlmRoleInfo,
  } from "./api";
  import { COPY_FAILED, copyText } from "./clipboard";
  import {
    NEW_ACCOUNT,
    buildLlmMint,
    isAlreadyGone,
    newLlmMintDraft,
    pickOwner,
    runMint,
    type LlmMintErrors,
  } from "./keyMint";
  import { relFromPicked, scopeFor } from "./ltreeScope";
  import {
    loadServiceAccounts,
    refreshServiceAccounts,
    serviceAccounts,
    upsertServiceAccount,
  } from "./serviceAccounts.svelte";
  import { Alert, Badge, Button, Checkbox, DataTable, Field, Input, Select, confirm, toast } from "./ui";

  let keys = $state<LlmKey[]>([]);
  let roles = $state<LlmRoleInfo[]>([]);
  let libraries = $state<Library[]>([]);
  let loadError = $state("");
  let librariesError = $state("");
  let mintError = $state("");
  let revokeError = $state("");
  let loaded = $state(false);

  let showMint = $state(false);
  // 2026-08-20: LLM keys are owned by a service account like plain API keys.
  let mintAccount = $state<string>("");
  let newAccountName = $state("");
  let draft = $state(newLlmMintDraft("librarian"));
  let fieldErrors = $state<LlmMintErrors>({});
  // Path-scope picker (M10): a library, then a folder under its root.
  let scopeLibrary = $state("");
  let showPicker = $state(false);
  let minted = $state<LlmKey | null>(null);
  let copied = $state(false);

  // Owner default (I11): keep a still-enabled pick, else the first enabled account.
  $effect(() => {
    const next = pickOwner(serviceAccounts.rows, mintAccount);
    if (next !== mintAccount) mintAccount = next;
  });

  async function load() {
    try {
      const [k, r] = await Promise.all([listLlmKeys(), listLlmRoles()]);
      keys = k.keys;
      roles = r.roles;
      loaded = true;
      loadError = "";
    } catch (e) {
      loadError = friendlyError(e, "manage LLM keys");
    }
  }
  async function loadLibraries() {
    try {
      libraries = await cachedLibraries();
      librariesError = "";
    } catch (e) {
      librariesError = friendlyError(e, "list libraries");
    }
  }
  onMount(() => {
    void load();
    void loadServiceAccounts();
    void loadLibraries();
  });
  // The show-once secret never outlives the panel (M19).
  let destroyed = false;
  onDestroy(() => {
    destroyed = true;
    minted = null;
  });
  // Ledger 89: one mint at a time.
  let minting = $state(false);

  const roleInfo = $derived(roles.find((r) => r.name === draft.role));
  const yesNo = (b: boolean | undefined) => (b === undefined ? "" : b ? "yes" : "no");
  const pickerLibrary = $derived(libraries.find((l) => l.id === scopeLibrary));

  function toggleLibrary(id: string, on: boolean) {
    draft.libraries = on ? [...draft.libraries, id] : draft.libraries.filter((x) => x !== id);
  }

  function openPicker() {
    if (!pickerLibrary) {
      fieldErrors = { ...fieldErrors, path_scope: "Pick a library first." };
      return;
    }
    fieldErrors = { ...fieldErrors, path_scope: undefined };
    showPicker = true;
  }
  function onPickPath(abs: string) {
    showPicker = false;
    const lib = pickerLibrary;
    if (!lib) return;
    const rel = relFromPicked(lib.root_path, abs);
    if (rel === null) {
      fieldErrors = { ...fieldErrors, path_scope: `That folder is outside ${lib.name} (${lib.root_path}).` };
      return;
    }
    const r = scopeFor(lib.id, rel);
    if (r.scope) {
      draft.pathScope = r.scope;
      fieldErrors = { ...fieldErrors, path_scope: undefined };
    } else {
      fieldErrors = { ...fieldErrors, path_scope: r.error };
    }
  }

  async function mint(e: SubmitEvent) {
    e.preventDefault();
    let touchedAccounts = false;
    try {
      // Ledger 88/89 (keyMint.runMint): no double submit, an unsaved key on
      // screen is only replaced after a confirm, and a key that lands after
      // the panel is gone is revoked (its secret could never be shown).
      const out = await runMint<LlmKey>(
        {
          busy: () => minting,
          setBusy: (b) => (minting = b),
          unsavedSecret: () => !!minted?.key,
          confirmReplace: () =>
          confirm({
            title: "Replace the key you have not saved?",
            message: "The key on screen is shown only once. Minting another removes it from this page; copy it first if you still need it.",
            confirmLabel: "Mint another",
            tone: "danger",
          }),
          gone: () => destroyed,
          discard: async (k) => {
            try {
              await revokeLlmKey(k.id);
              toast(`LLM key "${k.name}" finished minting after you left the page; its secret could not be shown, so it was revoked.`, { tone: "warn" });
            } catch {
              toast(`LLM key "${k.name}" finished minting after you left the page and could not be revoked. Revoke it under LLM access keys.`, { tone: "warn" });
            }
          },
        },
        async () => {
          mintError = "";
          // Validate everything BEFORE an inline service account can be created.
          const built = buildLlmMint(draft);
          fieldErrors = built.errors;
          if (!built.body) return null;
          if (mintAccount === NEW_ACCOUNT && !newAccountName.trim()) {
            mintError = "Name the new service account.";
            return null;
          }
          if (mintAccount === NEW_ACCOUNT) {
            // I11: the account exists from here on — select it, so a failed mint
            // retries against it instead of creating a second one.
            const created = await createServiceAccount({ name: newAccountName.trim() });
            touchedAccounts = true;
            upsertServiceAccount(created);
            mintAccount = created.id;
          }
          if (!mintAccount) {
            mintError = "Pick the service account this key belongs to.";
            return null;
          }
          return await mintLlmKey({ ...built.body, service_account_id: mintAccount });
        },
      );
      if (out.kind !== "minted") return;
      minted = out.key;
      copied = false;
      touchedAccounts = true; // key count changed
      newAccountName = "";
      draft = newLlmMintDraft(draft.role);
      scopeLibrary = "";
      showMint = false;
      await load();
    } catch (e2) {
      if (!destroyed) mintError = friendlyError(e2, "mint an LLM key");
    } finally {
      if (touchedAccounts && !destroyed) await refreshServiceAccounts();
    }
  }

  async function revoke(k: LlmKey) {
    const ok = await confirm({
      title: `Revoke LLM key "${k.name}" (${k.prefix}…)?`,
      message: "Clients using it stop working immediately.",
      confirmLabel: "Revoke",
      tone: "danger",
    });
    if (!ok) return;
    revokeError = "";
    try {
      await revokeLlmKey(k.id);
    } catch (e2) {
      // M9: already revoked elsewhere is the outcome asked for, not an error.
      if (!isAlreadyGone(e2)) {
        revokeError = friendlyError(e2, "revoke this key");
        return;
      }
    }
    keys = keys.filter((x) => x.id !== k.id);
    await Promise.all([load(), refreshServiceAccounts()]);
  }

  async function copyKey() {
    if (!minted?.key) return;
    if (!(await copyText(minted.key))) return toast(COPY_FAILED, { tone: "warn" });
    copied = true;
    setTimeout(() => (copied = false), 1500);
  }

  /** I10: the operator says the key is stored; drop it from memory. */
  function dismissMinted() {
    minted = null;
    copied = false;
  }

  function fmt(iso: string | null): string {
    return iso ? fmtDateTime(iso) : "—";
  }
</script>

{#snippet nameCell(k: LlmKey)}{k.name}{/snippet}
{#snippet prefixCell(k: LlmKey)}<span class="font-mono text-xs">{k.prefix}…</span>{/snippet}
{#snippet roleCell(k: LlmKey)}
  <Badge>{k.role}</Badge>
  {#if k.role_description}<div class="mt-0.5 text-xs text-muted">{k.role_description}</div>{/if}
  {#if k.path_scope}<div class="mt-0.5 text-xs text-muted">scoped: <span class="font-mono">{k.path_scope}</span></div>{/if}
{/snippet}
{#snippet contentCell(k: LlmKey)}{k.content_access ? "yes" : "no"}{/snippet}
{#snippet expiresCell(k: LlmKey)}{fmt(k.expires_at)}{/snippet}
{#snippet callsCell(k: LlmKey)}
  <span class="tabular-nums">{(k.tool_calls ?? 0).toLocaleString()}</span>
  {#if k.last_call_at}<div class="text-xs text-muted">last tool call {fmt(k.last_call_at)}</div>{/if}
{/snippet}
{#snippet lastUsedCell(k: LlmKey)}{fmt(k.last_used_at)}{/snippet}
{#snippet actionsCell(k: LlmKey)}
  <div class="flex justify-end">
    <Button size="sm" variant="danger" onclick={() => revoke(k)}>Revoke</Button>
  </div>
{/snippet}

<section class="mt-8">
  <div class="flex items-center gap-3">
    <h3 class="text-lg font-semibold">LLM access keys</h3>
    <Button
      variant={showMint ? "secondary" : "primary"}
      onclick={() => { showMint = !showMint; mintError = ""; fieldErrors = {}; }}
    >{showMint ? "Cancel" : "Mint key"}</Button>
  </div>
  <p class="mt-1 text-sm text-muted">
    Role-scoped keys for LLM tool clients (OpenWebUI external tools, Ollama
    loops, MCP). Point the client at <code>/api/llm/v1</code> with the key as a
    Bearer token; fetch <code>/api/llm/v1/system-prompt</code> with the same key
    for the ready-made, role-accurate system prompt.
  </p>

  {#if minted?.key}
    <Alert tone="warn" class="mt-3" title="Key minted — copy it now; it is never shown again.">
      <div class="mt-2 flex flex-wrap items-center gap-2">
        <code class="break-all rounded-control bg-surface px-2 py-1 text-fg">{minted.key}</code>
        <Button size="sm" onclick={copyKey}>{copied ? "Copied" : "Copy"}</Button>
        <Button size="sm" variant="primary" onclick={dismissMinted}>I have saved it</Button>
      </div>
    </Alert>
  {/if}

  {#if showMint}
    <form class="mt-3 grid max-w-2xl gap-3 rounded-control border border-border p-4" novalidate onsubmit={mint}>
      <Field label="Name" required error={fieldErrors.name}>
        <Input bind:value={draft.name} placeholder="openwebui-librarian" />
      </Field>
      <Field
        label="Service account (owner)"
        hint="Disable the account to cut all its keys at once; delete it to revoke them (accounts are managed on the Admin tab)."
      >
        <Select bind:value={mintAccount}>
          {#each serviceAccounts.rows as a (a.id)}
            <option value={a.id} disabled={a.disabled}>{a.name}{a.disabled ? " (disabled)" : ""}</option>
          {/each}
          <option value={NEW_ACCOUNT}>+ new service account…</option>
        </Select>
      </Field>
      {#if serviceAccounts.error}
        <Alert tone="danger">
          Service accounts did not load: {serviceAccounts.error}
          <Button size="sm" variant="secondary" class="ml-2" onclick={() => void refreshServiceAccounts()}>Retry</Button>
        </Alert>
      {/if}
      {#if mintAccount === NEW_ACCOUNT}
        <Field label="New service account name">
          <Input bind:value={newAccountName} placeholder="e.g. openwebui, home-assistant" />
        </Field>
      {/if}
      <Field
        label="Role"
        hint={roleInfo ? `${roleInfo.description} Tools: ${roleInfo.tools.join(", ")}.` : undefined}
      >
        <Select bind:value={draft.role}>
          {#each roles as r (r.name)}
            <option value={r.name}>{r.name}</option>
          {/each}
        </Select>
      </Field>
      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <Field label="Document content" hint="Whether the key may read extracted text (body/OCR).">
          <Select bind:value={draft.contentAccess}>
            <option value="">Role default{roleInfo ? ` (${yesNo(roleInfo.content_access)})` : ""}</option>
            <option value="allow">Allow</option>
            <option value="deny">Deny</option>
          </Select>
        </Field>
        <Field label="Reveal paths" hint="Whether tool results include file paths.">
          <Select bind:value={draft.revealPaths}>
            <option value="">Role default{roleInfo ? ` (${yesNo(roleInfo.reveal_paths)})` : ""}</option>
            <option value="allow">Allow</option>
            <option value="deny">Deny</option>
          </Select>
        </Field>
        <Field label="Rate limit (requests/min, blank = server default)" error={fieldErrors.rate_limit}>
          <Input type="number" min="1" max="6000" bind:value={draft.rateLimit} />
        </Field>
        <Field label="Expires (days, blank = never)" error={fieldErrors.expires}>
          <Input type="number" min="1" max="3650" bind:value={draft.expires} />
        </Field>
      </div>
      <fieldset class="grid gap-1">
        <legend class="mb-1 text-xs font-medium text-fg">Libraries (none ticked = every library)</legend>
        {#if librariesError}
          <Alert tone="danger">
            Libraries did not load: {librariesError}
            <Button size="sm" variant="secondary" class="ml-2" onclick={() => void loadLibraries()}>Retry</Button>
          </Alert>
        {/if}
        {#each libraries as l (l.id)}
          <Checkbox
            label={l.name}
            description={l.root_path}
            checked={draft.libraries.includes(l.id)}
            onchange={(ev) => toggleLibrary(l.id, ev.currentTarget.checked)}
          />
        {/each}
      </fieldset>
      <div class="grid grid-cols-1 items-end gap-3 sm:grid-cols-[12rem_1fr_auto]">
        <Field label="Path scope: library">
          <Select bind:value={scopeLibrary}>
            <option value="">— pick to browse —</option>
            {#each libraries as l (l.id)}<option value={l.id}>{l.name}</option>{/each}
          </Select>
        </Field>
        <Field
          label="Path scope (optional, ltree)"
          error={fieldErrors.path_scope}
          hint="Restricts the key to one folder. Browse fills it in; typing a scope by hand is still allowed."
        >
          <Input class="font-mono" bind:value={draft.pathScope} placeholder="lib_<uuid hex>.movies" />
        </Field>
        <Button variant="secondary" onclick={openPicker}>Browse…</Button>
      </div>
      <div>
        <Button type="submit" variant="primary" disabled={minting}>{minting ? "Minting…" : "Mint"}</Button>
      </div>
      {#if mintError}
        <Alert tone="danger" onDismiss={() => (mintError = "")}>{mintError}</Alert>
      {/if}
    </form>
    {#if showPicker && pickerLibrary}
      <FolderPicker initial={pickerLibrary.root_path} onPick={onPickPath} onClose={() => (showPicker = false)} />
    {/if}
  {/if}

  <!-- Height held for the rows (CLS): `reserve` keeps the panels below out
       of view on phones until the cards arrive; from md a floor on the table
       while it loads. -->
  <DataTable
    class="mt-3 {loaded ? '' : 'md:min-h-48 lg:min-h-24'}"
    reserve="min-h-64 md:min-h-0"
    caption="LLM access keys"
    captionHidden
    columns={[
      { key: "name", label: "Name", cell: nameCell },
      { key: "prefix", label: "Prefix", cell: prefixCell },
      { key: "role", label: "Role", cell: roleCell },
      { key: "content_access", label: "Content", cell: contentCell },
      { key: "rate_limit", label: "Rate/min" },
      { key: "expires_at", label: "Expires", cell: expiresCell },
      { key: "tool_calls", label: "Calls", align: "right", cell: callsCell },
      { key: "last_used_at", label: "Last used", cell: lastUsedCell },
      { key: "actions", label: "Actions", align: "right", cell: actionsCell },
    ]}
    rows={keys}
    rowKey={(k) => k.id}
    loading={!loaded}
    error={loadError || null}
    onRetry={load}
    emptyMessage="No LLM keys yet. Use “Mint key” to create one for an LLM tool client."
  />
  {#if revokeError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (revokeError = "")}>{revokeError}</Alert>
  {/if}
</section>
