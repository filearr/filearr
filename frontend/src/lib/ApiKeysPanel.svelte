<script lang="ts">
  import { fmtDateTime } from "./format";
  // Ordinary API keys: read / write / admin Bearer tokens for *arr-style
  // integrations, scripts and dashboards. Distinct from LLM access keys (those
  // carry a facade role and are pinned to read). Key material is shown exactly
  // once at mint time.
  import { onDestroy, onMount } from "svelte";
  import {
    listApiKeys,
    listApiKeyScopes,
    mintApiKey,
    revokeApiKey,
    createServiceAccount,
    friendlyError,
    type ApiKeyRow,
    type ApiKeyScope,
    type ApiKeyScopeInfo,
  } from "./api";
  import { COPY_FAILED, copyText } from "./clipboard";
  import { NEW_ACCOUNT, isAlreadyGone, pickOwner, runMint } from "./keyMint";
  import { impliedBy, toggleScope } from "./keyScopes";
  import { intOrNull } from "./numInput";
  import {
    loadServiceAccounts,
    refreshServiceAccounts,
    serviceAccounts,
    upsertServiceAccount,
  } from "./serviceAccounts.svelte";
  import { Alert, Badge, Button, Checkbox, DataTable, Field, Input, Select, confirm, toast } from "./ui";

  let keys = $state<ApiKeyRow[]>([]);
  let scopes = $state<ApiKeyScopeInfo[]>([]);
  let mintAccount = $state("");
  let newAccountName = $state("");
  let loadError = $state("");
  let mintError = $state("");
  let revokeError = $state("");
  let loaded = $state(false);

  let showMint = $state(false);
  let mintName = $state("");
  // Held expanded (I9): write ⇒ read, admin ⇒ write ⇒ read, as the server stores it.
  let mintScopes = $state<ApiKeyScope[]>(["read"]);
  // bind:value on a number input writes a number, or null when emptied.
  let mintExpires = $state<number | null>(null);
  let expiresError = $state("");
  let minted = $state<ApiKeyRow | null>(null);
  let copied = $state(false);

  // Owner default (I11): keep a still-enabled pick, else the first enabled account.
  $effect(() => {
    const next = pickOwner(serviceAccounts.rows, mintAccount);
    if (next !== mintAccount) mintAccount = next;
  });

  async function load() {
    try {
      const [k, s] = await Promise.all([listApiKeys(), listApiKeyScopes()]);
      keys = k.keys;
      scopes = s.scopes;
      loaded = true;
      loadError = "";
    } catch (e) {
      loadError = friendlyError(e, "manage API keys");
    }
  }
  onMount(() => {
    void load();
    void loadServiceAccounts();
  });
  // The show-once secret never outlives the panel (M19).
  let destroyed = false;
  onDestroy(() => {
    destroyed = true;
    minted = null;
  });
  // Ledger 89: one mint at a time.
  let minting = $state(false);

  async function mint(e: SubmitEvent) {
    e.preventDefault();
    let touchedAccounts = false;
    try {
      // Ledger 88/89 (keyMint.runMint): no double submit, an unsaved key on
      // screen is only replaced after a confirm, and a key that lands after
      // the panel is gone is revoked (its secret could never be shown).
      const out = await runMint<ApiKeyRow>(
        {
          busy: () => minting,
          setBusy: (b) => (minting = b),
          unsavedSecret: () => !!minted?.key,
          confirmReplace: () =>
          confirm({
            title: "Replace the key you have not saved?",
            message: "The key on screen is shown only once. Creating another removes it from this page; copy it first if you still need it.",
            confirmLabel: "Create another",
            tone: "danger",
          }),
          gone: () => destroyed,
          discard: async (k) => {
            try {
              await revokeApiKey(k.id);
              toast(`API key "${k.name}" finished creating after you left the page; its secret could not be shown, so it was revoked.`, { tone: "warn" });
            } catch {
              toast(`API key "${k.name}" finished creating after you left the page and could not be revoked. Revoke it under API keys.`, { tone: "warn" });
            }
          },
        },
        async () => {
          mintError = "";
          expiresError = "";
          // The form is novalidate (it reports its own errors), so the name check
          // the native `required` used to make happens here.
          if (!mintName.trim()) {
            mintError = "Name the key.";
            return null;
          }
          if (mintScopes.length === 0) {
            mintError = "Pick at least one scope.";
            return null;
          }
          // The novalidate form drops the native min/max, so the expiry range is
          // checked here, before a service account can be created for a key that
          // would then fail (0 would otherwise mint a never-expiring key).
          const days = intOrNull(mintExpires, { min: 1, max: 3650 });
          if (mintExpires !== null && days === null) {
            expiresError = "Expiry must be 1–3650 whole days, or blank.";
            return null;
          }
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
          return await mintApiKey({
            name: mintName.trim(),
            scopes: mintScopes,
            expires_days: days,
            service_account_id: mintAccount,
          });
        },
      );
      if (out.kind !== "minted") return;
      minted = out.key;
      copied = false;
      touchedAccounts = true; // key count changed
      newAccountName = "";
      mintName = "";
      mintScopes = ["read"];
      mintExpires = null;
      showMint = false;
      await load();
    } catch (e2) {
      if (!destroyed) mintError = friendlyError(e2, "mint an API key");
    } finally {
      if (touchedAccounts && !destroyed) await refreshServiceAccounts();
    }
  }

  async function revoke(k: ApiKeyRow) {
    const ok = await confirm({
      title: `Revoke API key "${k.name}" (${k.prefix}…)?`,
      message: "Anything using it stops working immediately.",
      confirmLabel: "Revoke",
      tone: "danger",
    });
    if (!ok) return;
    revokeError = "";
    try {
      await revokeApiKey(k.id);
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

{#snippet nameCell(k: ApiKeyRow)}{k.name}{/snippet}
{#snippet accountCell(k: ApiKeyRow)}<span class="text-xs">{k.service_account ?? "—"}</span>{/snippet}
{#snippet prefixCell(k: ApiKeyRow)}<span class="font-mono text-xs">{k.prefix}…</span>{/snippet}
{#snippet scopesCell(k: ApiKeyRow)}
  <span class="inline-flex flex-wrap gap-1">
    {#each k.scopes as s (s)}
      <Badge tone={s === "admin" ? "danger" : "neutral"}>{s}</Badge>
    {/each}
  </span>
{/snippet}
{#snippet expiresCell(k: ApiKeyRow)}
  {fmt(k.expires_at)}{#if k.expired} <Badge tone="danger">expired</Badge>{/if}
{/snippet}
{#snippet lastUsedCell(k: ApiKeyRow)}{fmt(k.last_used_at)}{/snippet}
{#snippet createdCell(k: ApiKeyRow)}{fmt(k.created_at)}{/snippet}
{#snippet actionsCell(k: ApiKeyRow)}
  <div class="flex justify-end">
    <Button size="sm" variant="danger" onclick={() => revoke(k)}>Revoke</Button>
  </div>
{/snippet}

<section class="mt-8">
  <div class="flex items-center gap-3">
    <h3 class="text-lg font-semibold">API keys</h3>
    <Button
      variant={showMint ? "secondary" : "primary"}
      onclick={() => { showMint = !showMint; mintError = ""; expiresError = ""; }}
    >{showMint ? "Cancel" : "Create key"}</Button>
  </div>
  <p class="mt-1 text-sm text-muted">
    Bearer tokens for scripts, dashboards and <em>*arr</em>-style integrations:
    <code>Authorization: Bearer &lt;key&gt;</code> against <code>/api/v1</code>.
    Scopes are coarse (read / write / admin — admin implies the others). For LLM
    tool clients use the LLM access keys above instead.
  </p>

  {#if minted?.key}
    <Alert tone="warn" class="mt-3" title="Key created — copy it now; it is never shown again.">
      <div class="mt-2 flex flex-wrap items-center gap-2">
        <code class="break-all rounded-control bg-surface px-2 py-1 text-fg">{minted.key}</code>
        <Button size="sm" onclick={copyKey}>{copied ? "Copied" : "Copy"}</Button>
        <Button size="sm" variant="primary" onclick={dismissMinted}>I have saved it</Button>
      </div>
    </Alert>
  {/if}

  {#if showMint}
    <form class="mt-3 grid max-w-2xl gap-3 rounded-control border border-border p-4" novalidate onsubmit={mint}>
      <Field label="Name" required>
        <Input bind:value={mintName} placeholder="grafana-readonly" />
      </Field>
      <Field
        label="Service account (owner)"
        hint="Every key belongs to a service account — disable the account to cut all its keys at once, delete it to revoke them. Manage accounts below."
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
          <Input bind:value={newAccountName} placeholder="e.g. grafana, sonarr, backup-script" />
        </Field>
      {/if}
      <fieldset class="grid gap-2">
        <legend class="mb-1 text-xs font-medium text-fg">Scopes</legend>
        {#each scopes as s (s.name)}
          {@const by = impliedBy(s.name, mintScopes)}
          <Checkbox
            label={by ? `${s.name} (implied by ${by})` : s.name}
            description={s.description}
            checked={mintScopes.includes(s.name)}
            disabled={by !== null}
            onchange={(e) => (mintScopes = toggleScope(mintScopes, s.name, e.currentTarget.checked))}
          />
        {/each}
      </fieldset>
      <Field label="Expires (days, blank = never)" error={expiresError} class="max-w-xs">
        <Input type="number" min="1" max="3650" bind:value={mintExpires} />
      </Field>
      <div>
        <Button type="submit" variant="primary" disabled={minting}>{minting ? "Creating…" : "Create"}</Button>
      </div>
      {#if mintError}
        <Alert tone="danger" onDismiss={() => (mintError = "")}>{mintError}</Alert>
      {/if}
    </form>
  {/if}

  <!-- A floor on the table from md while it loads (CLS): about one row. -->
  <DataTable
    class="mt-3 {loaded || loadError ? '' : 'md:min-h-32 lg:min-h-20'}"
    caption="API keys"
    captionHidden
    columns={[
      { key: "name", label: "Name", cell: nameCell },
      { key: "service_account", label: "Service account", cell: accountCell },
      { key: "prefix", label: "Prefix", cell: prefixCell },
      { key: "scopes", label: "Scopes", cell: scopesCell },
      { key: "expires_at", label: "Expires", cell: expiresCell },
      { key: "last_used_at", label: "Last used", cell: lastUsedCell },
      { key: "created_at", label: "Created", cell: createdCell },
      { key: "actions", label: "Actions", align: "right", cell: actionsCell },
    ]}
    rows={keys}
    rowKey={(k) => k.id}
    loading={!loaded}
    error={loadError || null}
    onRetry={load}
    emptyMessage="No API keys yet. Use “Create key” to mint one."
  />
  {#if revokeError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (revokeError = "")}>{revokeError}</Alert>
  {/if}
</section>
