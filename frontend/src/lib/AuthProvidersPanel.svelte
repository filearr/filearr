<script lang="ts">
  import { fmtDate } from "./format";
  import {
    getAuthConfig, saveAuthConfig, testAuthProvider, fetchLdapCert, friendlyError, errorCode,
    ApiError, type AuthTestResult, type FetchCertResult,
  } from "./api";
  import {
    PROVIDERS, buildAuthProviderPayload, canClearSecret, clearTypedSecrets, endpointErrorKey,
    endpointRows, formFromConfig, hasSecret as storedHasSecret, sourceOf, testFailureLines,
    type AuthForm, type FieldErrors, type ProviderDef, type StoredConfig,
  } from "./authProviderPayload";
  import { Alert, Badge, Button, Checkbox, Field, Input, StateBlock, Textarea, confirm } from "./ui";

  // Admin > Authentication (2026-08-20): GUI configuration of AD/LDAP login, the
  // AD directory sync, and OIDC SSO — previously env-only (FILEARR_LDAP_* /
  // FILEARR_OIDC_*). A value saved here OVERRIDES the matching env default per
  // field; each field shows its source (gui | env). Save sends only the fields
  // that changed; secrets are write-only and follow ruling 5 (blank = keep,
  // explicit control = clear, a moved secret must be re-entered) — see
  // authProviderPayload.ts. Typed secrets leave component state after every
  // save/test, whatever the outcome (M19).

  type Provider = ProviderDef;

  let open = $state<Record<string, boolean>>({});
  let cfg = $state<Record<string, StoredConfig | null>>({});
  // Edit buffer per provider. Secrets stay empty unless typed.
  let form = $state<Record<string, AuthForm>>({});
  let fieldErrors = $state<Record<string, FieldErrors>>({});
  let busy = $state<Record<string, boolean>>({});
  let msg = $state<Record<string, string>>({});
  let testResult = $state<Record<string, AuthTestResult | null>>({});
  let fetched = $state<FetchCertResult | null>(null);
  let fetchBusy = $state(false);
  // Per-origin errors: a provider's config load (in place of its fields), its
  // Save/Test (under those buttons), and the CA fetch (under its button).
  let loadError = $state<Record<string, string>>({});
  let actionError = $state<Record<string, string>>({});
  let fetchError = $state("");

  /** The body for save/test/fetch, or null after showing the field errors. */
  function payloadFor(p: Provider): Record<string, unknown> | null {
    const r = buildAuthProviderPayload(p, form[p.id], cfg[p.id] ?? {});
    if (!r.ok) {
      fieldErrors[p.id] = r.errors;
      actionError[p.id] = "Check the highlighted fields.";
      return null;
    }
    fieldErrors[p.id] = {};
    return r.payload;
  }

  /** I-3: the server refused to move a stored secret (422
   *  secret_rebind_required): mark the secret field(s) or endpoint(s) it named. */
  function markRebind(p: Provider, e: unknown) {
    if (errorCode(e) !== "secret_rebind_required" || !(e instanceof ApiError)) return;
    const named = (e.detail as { fields?: unknown }).fields;
    const fields = Array.isArray(named) ? named.map(String) : [];
    const msg = friendlyError(e);
    const errs: FieldErrors = { ...(fieldErrors[p.id] ?? {}) };
    for (const fld of p.fields) if (fld.secret && fields.includes(fld.key)) errs[fld.key] = msg;
    // A new directory endpoint on another server without its own password:
    // the message goes under that endpoint's password input.
    const servers = (e.detail as { servers?: unknown }).servers;
    if (Array.isArray(servers)) for (const srv of servers) errs[endpointErrorKey(String(srv))] = msg;
    fieldErrors[p.id] = errs;
  }

  /** `confirmed` = the server fingerprint the admin compared; only then does the
   *  server use the bind password for the lookup. */
  async function fetchCert(p: Provider, confirmed?: string) {
    fetchError = ""; fetched = null;
    const body = payloadFor(p);
    if (!body) {
      // Report beside the Fetch button, not under Save.
      fetchError = actionError[p.id]; actionError[p.id] = "";
      return;
    }
    fetchBusy = true;
    try {
      fetched = await fetchLdapCert(confirmed ? { ...body, confirmed_sha256: confirmed } : body);
    } catch (e) {
      fetchError = friendlyError(e, "fetch the certificate");
    } finally {
      fetchBusy = false;
    }
  }

  function useFetchedCert(p: Provider) {
    if (fetched?.suggested_ca_pem) {
      form[p.id].values["ldap_tls_ca_cert_pem"] = fetched.suggested_ca_pem;
      fetched = null;
    }
  }

  function adopt(p: Provider, data: StoredConfig) {
    cfg[p.id] = data;
    form[p.id] = formFromConfig(p, data);
    fieldErrors[p.id] = {};
  }

  async function load(p: Provider) {
    loadError[p.id] = "";
    try {
      adopt(p, await getAuthConfig(p.id));
    } catch (e) {
      loadError[p.id] = friendlyError(e, "load this configuration");
    }
  }

  async function toggle(p: Provider) {
    open[p.id] = !open[p.id];
    if (open[p.id] && !cfg[p.id]) await load(p);
  }

  const source = (p: Provider, key: string): string => sourceOf(cfg[p.id], key);
  const hasSecret = (p: Provider, key: string): boolean => storedHasSecret(cfg[p.id], key);

  /** Checkbox writes. Turning on link-by-email asks first (I12e). */
  async function setBool(p: Provider, key: string, v: boolean) {
    const was = Boolean(form[p.id].values[key]);
    form[p.id].values[key] = v;
    if (key !== "oidc_link_by_email" || !v || was) return;
    const ok = await confirm({
      title: "Link SSO sign-ins to existing accounts by email?",
      message:
        "An OIDC sign-in whose email matches an existing local account signs in AS that account.",
      details: [
        "If your identity provider lets users set or change their own email without verifying it, anyone there can take over a Filearr account — including an admin — by claiming its email.",
        "Only enable this when the IdP verifies every email address and users cannot edit it.",
      ],
      confirmLabel: "Enable linking",
      tone: "danger",
    });
    if (!ok) form[p.id].values[key] = false;
  }

  async function save(p: Provider) {
    actionError[p.id] = ""; msg[p.id] = "";
    const body = payloadFor(p);
    if (!body) return;
    if (!Object.keys(body).length) {
      msg[p.id] = "No changes.";
      return;
    }
    busy[p.id] = true;
    try {
      adopt(p, await saveAuthConfig(p.id, body));
      msg[p.id] = "Saved.";
    } catch (e) {
      actionError[p.id] = friendlyError(e, "save this configuration");
      markRebind(p, e);
    } finally {
      form[p.id] = clearTypedSecrets(form[p.id]);
      busy[p.id] = false;
    }
  }

  async function runTest(p: Provider) {
    actionError[p.id] = ""; msg[p.id] = ""; testResult[p.id] = null;
    const body = payloadFor(p);
    if (!body) return;
    busy[p.id] = true;
    try {
      testResult[p.id] = await testAuthProvider(p.id, body);
    } catch (e) {
      actionError[p.id] = friendlyError(e, "run this test");
      markRebind(p, e);
    } finally {
      form[p.id] = clearTypedSecrets(form[p.id]);
      busy[p.id] = false;
    }
  }
</script>

{#snippet sourceBadge(p: Provider, key: string)}
  <Badge tone={source(p, key) === "gui" ? "accent" : "neutral"}>{source(p, key)}</Badge>
{/snippet}

<section class="mt-6 rounded-panel border border-border bg-surface-2 p-4">
  <h3 class="text-base font-semibold">Authentication</h3>
  <p class="mt-1 text-sm text-muted">
    Configure directory login and single sign-on from the console. A value set here
    overrides the matching <code>FILEARR_*</code> environment variable per field
    (the source is shown next to each). Secrets are stored encrypted and never shown.
  </p>

  {#each PROVIDERS as p (p.id)}
    <div class="mt-3 rounded-control border border-border">
      <!-- A disclosure, not an action: stays a raw button with token classes. -->
      <button
        type="button"
        class="flex w-full items-center justify-between px-4 py-3 text-left"
        aria-expanded={!!open[p.id]}
        onclick={() => toggle(p)}>
        <span>
          <span class="font-medium">{p.title}</span>
          <span class="ml-2 block text-xs text-muted sm:inline">{p.blurb}</span>
        </span>
        <span class="text-muted" aria-hidden="true">{open[p.id] ? "▲" : "▼"}</span>
      </button>

      {#if open[p.id]}
        <div class="border-t border-border px-4 py-3">
          {#if loadError[p.id]}
            <StateBlock state="error" compact message={loadError[p.id]} onRetry={() => load(p)} />
          {:else if !form[p.id]}
            <StateBlock state="loading" compact />
          {:else}
            <div class="grid grid-cols-1 gap-3 md:grid-cols-2">
              {#each p.fields as fld (fld.key)}
                {@const err = fieldErrors[p.id]?.[fld.key]}
                <div class="flex items-start gap-2 {fld.type === 'longtext' || fld.type === 'json' || fld.type === 'pem' ? 'md:col-span-2' : ''}">
                  {#if fld.readonly}
                    <div class="min-w-0 flex-1">
                      <Field label={fld.label} hint={fld.help}>
                        <Input type="text" readonly value={String(form[p.id].values[fld.key] ?? "")} />
                      </Field>
                      {#if source(p, fld.key) === "gui"}
                        <Checkbox size="sm" class="mt-1"
                          label="Remove the override stored here (it wins over the LDAP value)"
                          bind:checked={() => !!form[p.id].dropOverride[fld.key], (v) => (form[p.id].dropOverride[fld.key] = v)} />
                      {/if}
                    </div>
                  {:else if fld.type === "bool"}
                    <Checkbox class="flex-1" label={fld.label} description={fld.help}
                      bind:checked={() => Boolean(form[p.id].values[fld.key]), (v) => setBool(p, fld.key, v)} />
                  {:else if fld.type === "password"}
                    <div class="min-w-0 flex-1">
                      <Field label={fld.label} hint={fld.help} error={err}>
                        <Input type="password" autocomplete="new-password"
                          disabled={!!form[p.id].clearSecret[fld.key]}
                          placeholder={hasSecret(p, fld.key) ? "•••••• (stored — leave blank to keep)" : "not set"}
                          bind:value={() => form[p.id].secrets[fld.key] ?? "", (v) => (form[p.id].secrets[fld.key] = String(v ?? ""))} />
                      </Field>
                      {#if canClearSecret(cfg[p.id], fld.key)}
                        <Checkbox size="sm" class="mt-1" label="Clear stored secret"
                          bind:checked={() => !!form[p.id].clearSecret[fld.key], (v) => (form[p.id].clearSecret[fld.key] = v)} />
                      {/if}
                    </div>
                  {:else}
                    <Field class="min-w-0 flex-1" label={fld.label} hint={fld.help} error={err}>
                      {#if fld.type === "number"}
                        <Input type="number" bind:value={form[p.id].values[fld.key] as number | null} />
                      {:else if fld.type === "pem"}
                        <Textarea rows={4} placeholder="-----BEGIN CERTIFICATE-----" class="font-mono text-xs"
                          bind:value={form[p.id].values[fld.key] as string} />
                      {:else if fld.type === "longtext" || fld.type === "json"}
                        <Textarea rows={fld.type === "json" ? 5 : 2} class="font-mono text-xs"
                          bind:value={form[p.id].values[fld.key] as string} />
                      {:else}
                        <Input type="text" bind:value={form[p.id].values[fld.key] as string} />
                      {/if}
                    </Field>
                  {/if}
                  {@render sourceBadge(p, fld.key)}
                </div>
                {#if fld.type === "json"}
                  {#each endpointRows(form[p.id], cfg[p.id]) as row (row.server)}
                    <div class="md:col-span-2">
                      <Field label={`Bind password — ${row.server}`}
                        hint={row.renamedFrom
                          ? `Renamed from ${row.renamedFrom}: its stored password is not carried over.`
                          : row.fromEnv
                            ? "Set in the environment. Saving here copies it (encrypted) into the console config; later env changes then no longer apply."
                            : undefined}
                        error={fieldErrors[p.id]?.[endpointErrorKey(row.server)]}>
                        <Input type="password" autocomplete="new-password"
                          disabled={!!form[p.id].endpointClear[row.server]}
                          placeholder={row.storedPassword ? "•••••• (stored — leave blank to keep)" : "not set"}
                          bind:value={() => form[p.id].endpointSecrets[row.server] ?? "", (v) => (form[p.id].endpointSecrets[row.server] = String(v ?? ""))} />
                      </Field>
                      {#if row.storedPassword || row.renamedFrom}
                        <Checkbox size="sm" class="mt-1"
                          label={row.storedPassword ? "Clear stored password" : "Save without a password"}
                          bind:checked={() => !!form[p.id].endpointClear[row.server], (v) => (form[p.id].endpointClear[row.server] = v)} />
                      {/if}
                    </div>
                  {/each}
                {/if}
                {#if fld.type === "pem"}
                  <div class="md:col-span-2">
                    <Button size="sm" disabled={fetchBusy} onclick={() => fetchCert(p)}>
                      {fetchBusy ? "fetching…" : "Fetch from server"}
                    </Button>
                    {#if fetchError}
                      <Alert tone="danger" class="mt-2" onDismiss={() => (fetchError = "")}>{fetchError}</Alert>
                    {/if}
                    {#if fetched}
                      {#if fetched.ok}
                        <Alert tone="warn" class="mt-2 text-xs"
                          title={`Verify this fingerprint out-of-band before trusting (${fetched.host}:${fetched.port})`}>
                          {#each fetched.chain ?? [] as c, i}
                            <div class="mt-1 border-t border-border pt-1">
                              <div><span class="text-muted">{i === 0 ? "leaf" : c.is_self_signed ? "root CA" : "CA"}:</span> {c.subject}
                                {#if c.via_aia}<span title="Not presented by the server — retrieved by following the certificate's Authority Information Access pointer"><Badge tone="warn" class="ml-1">via AIA</Badge></span>{/if}</div>
                              <div class="text-muted">issuer: {c.issuer}</div>
                              <div class="font-mono break-all">SHA-256: {c.sha256}</div>
                              <div class="text-muted">expires {fmtDate(c.not_after)}</div>
                            </div>
                          {/each}
                          <div class="mt-1 text-fg">{fetched.note}</div>
                          {#if fetched.confirm_sha256}
                            {@const pin = fetched.confirm_sha256}
                            <Button size="sm" variant="primary" class="mt-1" disabled={fetchBusy} onclick={() => fetchCert(p, pin)}>
                              Fingerprint matches: look up the CA
                            </Button>
                          {/if}
                          <Button size="sm" variant={fetched.confirm_sha256 ? "secondary" : "primary"} class="mt-1" onclick={() => useFetchedCert(p)}>
                            Use this CA (fills the box — review, then Save)
                          </Button>
                        </Alert>
                      {:else}
                        <Alert tone="danger" class="mt-2 text-xs" onDismiss={() => (fetched = null)}>✗ {fetched.error}</Alert>
                      {/if}
                    {/if}
                  </div>
                {/if}
              {/each}
            </div>

            <div class="mt-3 flex flex-wrap items-center gap-2">
              <Button variant="primary" disabled={busy[p.id]} onclick={() => save(p)}>
                {busy[p.id] ? "…" : "Save"}
              </Button>
              {#if p.test}
                <Button disabled={busy[p.id]} onclick={() => runTest(p)}>{p.test}</Button>
              {/if}
              {#if msg[p.id]}<span class="text-sm text-ok" role="status">{msg[p.id]}</span>{/if}
            </div>
            {#if actionError[p.id]}
              <Alert tone="danger" class="mt-2" onDismiss={() => (actionError[p.id] = "")}>{actionError[p.id]}</Alert>
            {/if}

            {#if testResult[p.id]}
              {@const t = testResult[p.id]!}
              <Alert tone={t.ok ? "ok" : "danger"} class="mt-2" onDismiss={() => (testResult[p.id] = null)}>
                {#if t.ok}
                  {#if t.detail}<div>✓ {t.detail}</div>{/if}
                  {#if t.users != null}<div>Users: {t.users} · Groups: {t.groups}</div>{/if}
                  {#if t.issuer}<div>✓ Issuer: {t.issuer}</div><div class="text-xs opacity-80">token: {t.token_endpoint} · jwks: {t.jwks_uri}</div>{/if}
                  {#if t.endpoints}
                    {#each t.endpoints as ep}
                      <div>{ep.ok ? "✓" : "✗"} {ep.label}: {ep.ok ? `${ep.users} users, ${ep.groups} groups` : ep.error}</div>
                    {/each}
                  {/if}
                {:else}
                  {#each testFailureLines(t) as line, i (i)}<div>{line}</div>{/each}
                {/if}
              </Alert>
            {/if}
          {/if}
        </div>
      {/if}
    </div>
  {/each}
</section>
