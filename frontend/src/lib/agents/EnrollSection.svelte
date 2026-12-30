<script lang="ts">
  import { fmtDateTime } from "../format";
  import { Alert, Badge, Button, Checkbox, DataTable, Field, Input, Select, Skeleton, type Tone } from "../ui";
  import { AGENT_LOG_LEVELS, type EnrollmentTokenOut } from "../api";
  import { agentsContext } from "./AgentsController.svelte";

  // Agents → Enrollment (P9 4b): the enrollment-token mint, the console
  // installer sidecar and the token table. Moved verbatim from the page.
  const c = agentsContext.get();

  function fmt(iso: string | null): string {
    return iso ? fmtDateTime(iso) : "—";
  }
  /** Enrollment-token status: active is usable, consumed is spent history, and
   *  anything else (expired) is the one that needs attention. */
  function tokenTone(s: string): Tone {
    if (s === "active") return "ok";
    if (s === "consumed") return "neutral";
    return "warn";
  }
  /** The lifecycle one-liner is fetched from this origin into an elevated shell. */
  const plainHttp = location.protocol === "http:";
</script>

<!-- ---- enrollment-token table cells ---------------------------------------- -->
{#snippet tokenHashCell(t: EnrollmentTokenOut)}
  <span class="font-mono text-xs">{t.token_hash.slice(0, 12)}…</span>
{/snippet}

{#snippet tokenGroupsCell(t: EnrollmentTokenOut)}
  <span title="Groups the enrolling agent joins on top of Global.">
    {t.config_group_names.length ? t.config_group_names.join(", ") : "Global only"}
  </span>
{/snippet}

{#snippet tokenStatusCell(t: EnrollmentTokenOut)}
  <Badge tone={tokenTone(t.status)}>{t.status}</Badge>
{/snippet}

{#snippet tokenExpiresCell(t: EnrollmentTokenOut)}
  <span class="text-muted">{fmt(t.expires_at)}</span>
{/snippet}

{#snippet tokenActionsCell(t: EnrollmentTokenOut)}
  <div class="flex flex-wrap justify-end gap-1">
    {#if t.status === "active"}
      <Button size="sm" variant="danger" onclick={() => c.dropToken(t.token_hash)}>revoke</Button>
    {:else}
      <Button size="sm" variant="danger" onclick={() => c.dropToken(t.token_hash, true)}>delete</Button>
    {/if}
  </div>
  {#if c.tokenErr[t.token_hash]}
    <Alert tone="danger" class="mt-1 text-left" onDismiss={() => (c.tokenErr[t.token_hash] = "")}>{c.tokenErr[t.token_hash]}</Alert>
  {/if}
{/snippet}

<!-- Enrollment & installer card -->
<div class="mt-4 rounded-panel border border-border p-4">
  <h3 class="font-medium">Enrollment &amp; installer</h3>
  <p class="mt-1 text-xs text-muted">
    Mint a single-use, short-lived enrollment token — or generate a full installer
    sidecar (<code class="font-mono">filearr-agent.json</code>) the console agent
    consumes directly. Tokens are shown once and never stored in the clear.
  </p>
  <p class="mt-2 text-xs text-muted"
    title="One script for the whole Windows agent lifecycle, pre-configured with this central's URL: on a machine without the agent it provisions (mints its own enrollment token via the API, installs the service, sets scan roots); on a machine with the agent it updates the binary and applies config changes (-ScanRoot, -MtlsUrl). Requires an elevated PowerShell. Updates and reconfiguration need no key. Provisioning on an authenticated central needs -ApiKey, and minting a token is admin-only: create a dedicated key that expires in a day for the install, revoke it afterwards, and never pass your own long-lived key on a command line (it lands in the shell history).">
    <b>Windows one-script lifecycle:</b>
    <code class="font-mono break-all select-all">irm {location.origin}/api/v1/agent-dist/manage-windows-agent.ps1 -OutFile manage-windows-agent.ps1</code>
    — then <code class="font-mono">.\manage-windows-agent.ps1 -ScanRoot D:\media</code> (elevated; add <code class="font-mono">-ApiKey</code> with an admin key when sign-in is on); the same script updates and reconfigures on later runs without a key.
  </p>
  <p class="mt-2 text-xs text-muted">
    <b>Without an admin key:</b> mint a token below, then in an elevated PowerShell run
    <code class="font-mono break-all select-all">irm {location.origin}/api/v1/agent-dist/install.ps1 -OutFile install-agent.ps1</code>
    and <code class="font-mono">.\install-agent.ps1 -Token &lt;token&gt;</code>.
  </p>
  {#if plainHttp}
    <Alert tone="warn" live={false} class="mt-2 text-xs">
      This console is served over plain <code class="font-mono">http</code>, so the
      script above would travel unencrypted and unauthenticated into an elevated
      shell, and a provisioning key would cross the network in the clear. Fetch it
      from this central's <code class="font-mono">https</code> address instead.
    </Alert>
  {/if}

  <!-- Simple token mint -->
  <div class="mt-3 flex flex-wrap items-end gap-3">
    <fieldset
      title="The configuration groups the enrolling agent joins, by NAME (a token is minted before the agent exists, so there is nothing to assign ids to yet). Global is joined automatically — selecting nothing is a complete answer, not an unconfigured one. A name that no longer exists at enrollment time is skipped rather than failing the enrollment.">
      <legend class="text-xs font-medium text-fg">configuration groups (joined at enrollment)</legend>
      <div class="mt-1 flex flex-wrap gap-2 text-xs">
        {#each c.groups.filter((g) => !g.is_system) as g (g.id)}
          <Checkbox
            size="sm"
            class="rounded-control border border-border px-2 py-1"
            label={g.name}
            title={`Priority ${g.priority}. ${g.member_count} member agent(s) today.`}
            checked={c.newGroupNames.includes(g.name)}
            onchange={(e) => c.toggleMintGroup(g.name, e.currentTarget.checked)} />
        {:else}
          {#if c.partLoaded("groups")}
            <span class="text-muted">No groups beyond Global — the agent enrolls into the fleet-wide baseline.</span>
          {:else}
            <!-- One group chip's shape until the groups arrive, so the row
                 does not re-wrap around the empty-state sentence (CLS). -->
            <Skeleton class="h-7 w-32" />
          {/if}
        {/each}
      </div>
    </fieldset>
    <Field label="TTL (min, blank = default)" class="w-40">
      <Input
        type="number"
        min="1"
        placeholder="60"
        title="How long the minted token stays usable, in minutes. The token is single-use as well as short-lived: central consumes it on a successful enrollment. Range 1–1440. Blank uses the server default (60 minutes)."
        bind:value={c.newTtl} />
    </Field>
    <Button variant="primary" disabled={c.minting} onclick={c.mint}>Mint token</Button>
  </div>
  {#if c.mintErr}
    <Alert tone="danger" class="mt-2" onDismiss={() => (c.mintErr = "")}>{c.mintErr}</Alert>
  {/if}

  {#if c.minted}
    <Alert tone="warn" class="mt-2" title="Copy this token now — it will not be shown again.">
      <div class="mt-1 flex items-center gap-2">
        <code class="grow break-all font-mono text-xs">{c.minted.token}</code>
        <Button size="sm" onclick={c.copyMinted}>{c.mintedCopied ? "Copied" : "Copy"}</Button>
      </div>
      <p class="mt-1 text-xs">Expires {fmt(c.minted.expires_at)}</p>
    </Alert>
  {/if}

  <!-- Installer sidecar generator -->
  <div class="mt-5 border-t border-border pt-4">
    <h4 class="text-sm font-medium">Generate installer sidecar</h4>
    <div class="mt-2 flex flex-wrap items-end gap-3">
      <Field label="agent name (optional)" class="w-56">
        <Input
          title="Writes agent_name into the sidecar — the friendly name this agent shows under in the fleet table. Left blank, the agent uses the device's own hostname."
          placeholder="(auto from hostname)"
          bind:value={c.insName} />
      </Field>
      <fieldset
        title="Records these configuration groups on the enrollment token (and as config_group_names in the sidecar), so the agent joins them at enrollment instead of needing an assignment afterwards. Global is implicit.">
        <legend class="text-xs font-medium text-fg">configuration groups</legend>
        <div class="mt-1 flex flex-wrap gap-2 text-xs">
          {#each c.groups.filter((g) => !g.is_system) as g (g.id)}
            <Checkbox
              size="sm"
              class="rounded-control border border-border px-2 py-1"
              label={g.name}
              title={`Priority ${g.priority}. ${g.member_count} member agent(s) today.`}
              checked={c.insGroupIds.includes(g.id)}
              onchange={(e) => c.toggleInsGroup(g.id, e.currentTarget.checked)} />
          {:else}
            <span class="text-muted">Global only</span>
          {/each}
        </div>
      </fieldset>
      <Field label="log level" class="w-40">
        <Select
          title="Writes log_level into the sidecar. This is the ONE log-level setting a shipped agent actually reads (the per-group Log level below is stored but not yet enforced). The host can still override it with FILEARR_AGENT_LOG_LEVEL or -log-level; the sidecar is the lowest-precedence source. Takes effect at agent start. (default) leaves the key out, so the agent uses info."
          bind:value={c.insLogLevel}>
          <option value="">(default)</option>
          {#each AGENT_LOG_LEVELS as lvl}
            <option value={lvl}>{lvl}</option>
          {/each}
        </Select>
      </Field>
      <Button variant="primary" disabled={c.issuing} onclick={c.issueInstaller}>Generate</Button>
    </div>
    {#if c.installerErr}
      <Alert tone="danger" class="mt-2" onDismiss={() => (c.installerErr = "")}>{c.installerErr}</Alert>
    {/if}

    {#if c.installer}
      <Alert tone="warn" class="mt-3">
        <div class="flex flex-wrap items-center gap-2">
          <p class="font-medium">Sidecar (<code class="font-mono">filearr-agent.json</code>) — contains a show-once token.</p>
          <span class="grow"></span>
          <span class="text-xs">Token expires {fmt(c.installer.expires_at)}</span>
        </div>
        <pre class="mt-2 max-h-64 overflow-auto rounded-control bg-surface p-2 font-mono text-xs text-fg">{c.sidecarJson}</pre>
        <div class="mt-2 flex flex-wrap gap-2">
          <Button size="sm" onclick={c.copySidecar}>{c.sidecarCopied ? "Copied" : "Copy JSON"}</Button>
          <Button size="sm" variant="primary" onclick={c.downloadSidecar}>Download filearr-agent.json</Button>
        </div>

        <div class="mt-3">
          <p class="text-xs font-medium">Install one-liners</p>
          {#each [["windows", "Windows"], ["linux", "Linux"], ["macos", "macOS"]] as [os, label]}
            <div class="mt-1.5">
              <div class="flex items-center gap-2">
                <span class="w-16 text-xs">{label}</span>
                <Button size="sm" aria-label="Copy the {label} one-liner" onclick={() => c.copyHint(os as "windows" | "linux" | "macos")}>
                  {c.hintCopied === os ? "Copied" : "Copy"}
                </Button>
              </div>
              <pre class="mt-1 overflow-auto rounded-control bg-surface p-2 font-mono text-2xs text-fg">{c.installer.install_hint[os as "windows" | "linux" | "macos"]}</pre>
            </div>
          {/each}
          <p class="mt-1 text-2xs">
            Replace <code class="font-mono">{"{agent_id}"}</code> / <code class="font-mono">{"{version}"}</code>
            from the fleet console after enrollment (the artifact path is agent-authenticated).
          </p>
        </div>
      </Alert>
    {/if}
  </div>

  <!-- Enrollment tokens -->
  <h4 class="mt-5 text-sm font-medium">Enrollment tokens</h4>
  <!-- A floor on the table from md while it loads (CLS): one token row is about the
       loading row's height. -->
  <DataTable
    class="mt-1 {c.partLoaded("tokens") ? '' : 'md:min-h-20'}"
    caption="Enrollment tokens"
    captionHidden
    columns={[
      { key: "token_hash", label: "hash", cell: tokenHashCell },
      { key: "config_group_names", label: "config groups", cell: tokenGroupsCell },
      { key: "status", label: "status", cell: tokenStatusCell },
      { key: "expires_at", label: "expires", cell: tokenExpiresCell },
      { key: "actions", label: "Actions", align: "right", cell: tokenActionsCell },
    ]}
    rows={c.tokens}
    rowKey={(t) => t.token_hash}
    loading={!c.partLoaded("tokens")}
    emptyMessage="No enrollment tokens. Mint one above to enrol an agent." />
</div>
