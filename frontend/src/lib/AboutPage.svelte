<script lang="ts">
  // The About page (#/about) — "what is this deployment actually running?".
  //
  // WHY (user request, 2026-08-10): the console could not answer that question
  // anywhere, and it is the first question of every incident. Every number on
  // this page comes from the live backend process, the live database or the
  // live service (see GET /system/about); the frontend half is baked in at
  // build time because the image ships only dist/.
  //
  // NO OUTBOUND CALLS: the page links to upstream projects, it never fetches
  // from them, so it renders identically on an air-gapped box.
  //
  // The render helpers and the Markdown dump are in ./about (DOM-free, unit
  // tested) — this component is layout only.
  import { systemAbout, friendlyError } from "./api";
  import { Alert, Button, ScrollRegion, StateBlock } from "./ui";
  import { copyText } from "./clipboard";
  import { safeHref } from "./pathlinks";
  import {
    aboutMarkdown,
    buildTitle,
    embeddingSummary,
    formatBytes,
    formatWhen,
    keyFingerprintBad,
    keyFingerprintLabel,
    packageCell,
    serviceCell,
    shortSha,
    toolCell,
    platformLabel,
    type About,
    type Cell,
    type FrontendStack,
  } from "./about";
  import { errorCapture } from "./errorCapture";
  import { clientErrorsMarkdown, errorEntries } from "./errorLog";

  // BK-T1 key-fingerprint rows. Operator-facing names + the tooltip that
  // explains WHY a fingerprint of a secret is worth a row on this page at all.
  const KEY_FP_LABELS: Record<string, string> = {
    secret_key: "Secret key",
    ca_root: "Agent CA root",
  };
  const KEY_FP_TITLES: Record<string, string> = {
    secret_key:
      "sha256(FILEARR_SECRET_KEY)[:16] — never the key itself. Compared against the fingerprint recorded inside this database, which is what its encrypted alert-channel secrets were written under. A mismatch means those secrets can no longer be decrypted.",
    ca_root:
      "First 16 hex of the step-ca root fingerprint (public pinning material). A mismatch means the CA was replaced — every certificate it issued has stopped validating and agents need re-enrollment.",
  };

  let about = $state<About | null>(null);
  let error = $state("");
  let loaded = $state(false);
  let copied = $state("");

  // Build-time constant (vite.config.ts `define`). Guarded because the constant
  // is only substituted by a real build; a stray runtime without it must show
  // "unavailable" rather than throwing the page away.
  const frontend: FrontendStack | null =
    typeof __FRONTEND_STACK__ === "undefined" ? null : __FRONTEND_STACK__;

  async function load() {
    error = "";
    loaded = false;
    try {
      about = await systemAbout();
    } catch (e) {
      error = friendlyError(e, "view the build information for");
    } finally {
      loaded = true;
    }
  }

  $effect(() => {
    void load();
  });

  async function copyMarkdown() {
    if (!about) return;
    const ok = await copyText(aboutMarkdown(about, frontend) + "\n" + clientErrorsMarkdown(errorEntries(errorCapture.captured())));
    copied = ok ? "Copied to the clipboard." : "Copy failed — select the text manually.";
    setTimeout(() => (copied = ""), 4000);
  }

  const TONE: Record<Cell["tone"], string> = {
    ok: "text-fg",
    bad: "text-danger",
    // A host tool below its recommended minimum: working, but not doing what
    // you think. Amber, matching the outdated chips on the Agents page — the
    // two surfaces report the same tools and must look the same doing it.
    warn: "text-warn",
    muted: "text-muted",
  };
  // D9: every URL on this page is server-reported; only http(s) becomes a link.
  const WEB = { schemes: ["http", "https"] };
</script>

{#snippet ext(url: unknown, label: string | null, cls = "", title?: string | null)}
  {@const href = safeHref(url, WEB)}
  {#if href}
    <a class="{cls} underline hover:text-accent-text" href={href} target="_blank" rel="noopener noreferrer" {title}>{label}</a>
  {:else}
    <span class={cls} {title}>{label}</span>
  {/if}
{/snippet}

<div class="space-y-6">
  <header class="flex flex-wrap items-baseline gap-3">
    <h2 class="text-xl font-semibold text-fg">About this deployment</h2>
    <p class="grow text-xs text-muted">
      Every version below is read from the running process, database or service —
      not from a configuration file. This page makes no outbound network
      requests; the links open upstream documentation in a new tab.
    </p>
    <Button
      size="sm"
      disabled={!about}
      onclick={copyMarkdown}
      title="Copy the whole stack, and this tab's recent errors, as Markdown — paste it straight into a bug report.">
      Copy as Markdown
    </Button>
  </header>
  {#if copied}
    <p class="text-xs text-accent-text">{copied}</p>
  {/if}

  {#if error}
    <StateBlock state="error" message={error} onRetry={load} />
  {:else if !loaded}
    <StateBlock state="loading" />
  {:else if about}
    {@const app = about.application}

    <!-- Application ------------------------------------------------------- -->
    <section class="rounded-2xl border border-border bg-surface p-4">
      <h3 class="mb-3 text-sm font-semibold text-fg">Application</h3>
      <dl class="grid grid-cols-1 gap-x-6 gap-y-2 text-xs sm:grid-cols-2">
        <div class="flex gap-2">
          <dt class="w-36 shrink-0 text-muted">Version</dt>
          <dd class="font-mono break-all text-fg">{app.app_version}</dd>
        </div>
        <div class="flex gap-2">
          <dt class="w-36 shrink-0 text-muted" title="Resolved from the deploy stamp, the container image's build args, a git checkout, or — when none of those exist — the package version alone.">Build</dt>
          <dd class="font-mono break-all {app.build.source === 'runtime' ? 'text-muted' : 'text-fg'}">
            {buildTitle(app.build)}
          </dd>
        </div>
        <div class="flex gap-2">
          <dt class="w-36 shrink-0 text-muted">Python</dt>
          <dd class="text-fg">
            {app.python_implementation}
            {app.python_version}
          </dd>
        </div>
        {#if platformLabel(app)}
          <div class="flex gap-2">
            <dt class="w-36 shrink-0 text-muted">Platform</dt>
            <dd class="break-all text-fg">{platformLabel(app)}</dd>
          </div>
        {/if}
        <div class="flex gap-2">
          <dt class="w-36 shrink-0 text-muted">License</dt>
          <dd>
            {@render ext(app.license_url, app.license)}
          </dd>
        </div>
        <div class="flex gap-2">
          <dt class="w-36 shrink-0 text-muted" title="AGPL-3.0 §13: the Corresponding Source of this running instance.">Source</dt>
          <dd class="break-all">
            {@render ext(app.source_url, app.source_url)}
          </dd>
        </div>
        <!--
          BK-T1: the key-fingerprint rows. Rendered only when the environment
          actually configures the thing (state "unset" means there is nothing to
          say), so a stack with no alert channels and no CA gains no clutter —
          but a WRONG key is impossible to miss here, which is the entire point:
          restoring a dump under a fresh FILEARR_SECRET_KEY otherwise succeeds
          silently and leaves every encrypted channel secret unreadable.
        -->
        {#each Object.entries(app.key_fingerprints ?? {}) as [name, k] (name)}
          {#if k.state !== "unset"}
            {@const bad = keyFingerprintBad(k)}
            <div class="flex gap-2">
              <dt class="w-36 shrink-0 text-muted" title={KEY_FP_TITLES[name] ?? ""}>
                {KEY_FP_LABELS[name] ?? name}
              </dt>
              <dd class="font-mono break-all {bad ? 'text-danger' : 'text-fg'}">
                {keyFingerprintLabel(k)}
              </dd>
            </div>
          {/if}
        {/each}
      </dl>
      <!-- The consequence, in prose, straight from the backend's single source
           of wording (keyguard.SECRET_KEY_MISMATCH_REASON) so the log line, the
           dashboard banner and this page cannot drift apart. -->
      {#each Object.entries(app.key_fingerprints ?? {}) as [name, k] (name)}
        {#if keyFingerprintBad(k) && k.reason}
          <Alert tone="danger" class="mt-3">
            <span class="font-semibold">{KEY_FP_LABELS[name] ?? name} mismatch.</span>
            {k.reason}
            {#if k.recorded_at}
              <span class="block mt-1 opacity-80">Recorded {formatWhen(k.recorded_at)}.</span>
            {/if}
          </Alert>
        {/if}
      {/each}
    </section>

    <!-- Services ---------------------------------------------------------- -->
    <section class="rounded-2xl border border-border bg-surface p-4">
      <h3 class="mb-1 text-sm font-semibold text-fg">Services</h3>
      <p class="mb-3 text-xs text-muted">
        Probed live, one at a time. A service that cannot be reached says so here
        rather than blanking the row — that is itself the answer.
      </p>
      <ScrollRegion label="Services table">
        <table class="w-full min-w-[32rem] text-left text-xs">
          <caption class="sr-only">Services</caption>
          <thead class="text-muted">
            <tr><th scope="col" class="py-1 pr-4 font-medium">Service</th><th scope="col" class="py-1 pr-4 font-medium">Running version</th><th scope="col" class="py-1 font-medium">Notes</th></tr>
          </thead>
          <tbody>
            {#each about.services as s (s.name)}
              {@const cell = serviceCell(s)}
              <tr class="border-t border-border">
                <td class="py-1.5 pr-4">
                  {@render ext(s.url, s.name)}
                </td>
                <td class="py-1.5 pr-4 font-mono break-all {TONE[cell.tone]}" title={cell.hint ?? ""}>{cell.text}</td>
                <td class="py-1.5 text-muted">{s.detail ?? ""}</td>
              </tr>
            {/each}
          </tbody>
        </table>
      </ScrollRegion>
    </section>

    <!-- Backend dependencies ---------------------------------------------- -->
    <section class="rounded-2xl border border-border bg-surface p-4">
      <h3 class="mb-1 text-sm font-semibold text-fg">
        Backend dependencies (Python)
      </h3>
      <p class="mb-3 text-xs text-muted">
        The direct dependencies, with the version each is actually running in
        this process — not the version the project pins.
      </p>
      <ScrollRegion label="Backend dependencies (Python) table">
        <table class="w-full min-w-[32rem] text-left text-xs">
          <caption class="sr-only">Backend dependencies (Python)</caption>
          <thead class="text-muted">
            <tr><th scope="col" class="py-1 pr-4 font-medium">Package</th><th scope="col" class="py-1 pr-4 font-medium">Running version</th><th scope="col" class="py-1 font-medium">Documentation</th></tr>
          </thead>
          <tbody>
            {#each about.python_packages as p (p.name)}
              {@const cell = packageCell(p)}
              <tr class="border-t border-border">
                <td class="py-1.5 pr-4 text-fg">
                  {p.name}{#if p.optional}<span class="ml-1 text-muted" title="Installed as an optional extra.">(extra)</span>{/if}
                </td>
                <td class="py-1.5 pr-4 font-mono {TONE[cell.tone]}">{cell.text}</td>
                <td class="py-1.5 break-all">
                  {@render ext(p.url, p.url, "text-muted")}
                </td>
              </tr>
            {/each}
          </tbody>
        </table>
      </ScrollRegion>
    </section>

    <!-- Frontend bundle ---------------------------------------------------- -->
    <section class="rounded-2xl border border-border bg-surface p-4">
      <h3 class="mb-1 text-sm font-semibold text-fg">
        Frontend bundle
      </h3>
      {#if frontend}
        <p class="mb-3 text-xs text-muted">
          Recorded when this bundle was compiled — the deployed image ships only
          the built assets, so these are the versions baked into the JavaScript
          you are running. Built with Node
          <span class="font-mono">{frontend.node}</span> at
          <span class="font-mono">{formatWhen(frontend.built_at)}</span>.
        </p>
        <ScrollRegion label="Frontend bundle packages table">
          <table class="w-full min-w-[32rem] text-left text-xs">
            <caption class="sr-only">Frontend bundle packages</caption>
            <thead class="text-muted">
              <tr><th scope="col" class="py-1 pr-4 font-medium">Package</th><th scope="col" class="py-1 pr-4 font-medium">Built version</th><th scope="col" class="py-1 pr-4 font-medium">Role</th><th scope="col" class="py-1 font-medium">Documentation</th></tr>
            </thead>
            <tbody>
              {#each frontend.packages as p (p.name)}
                <tr class="border-t border-border">
                  <td class="py-1.5 pr-4 text-fg">{p.name}</td>
                  <td class="py-1.5 pr-4 font-mono text-fg">{p.version}</td>
                  <td class="py-1.5 pr-4 text-muted">{p.kind === "runtime" ? "ships in the bundle" : "build tooling"}</td>
                  <td class="py-1.5 break-all">
                    {@render ext(p.url, p.url, "text-muted")}
                  </td>
                </tr>
              {/each}
            </tbody>
          </table>
        </ScrollRegion>
      {:else}
        <p class="text-xs text-muted">
          Build-time frontend information is unavailable in this build.
        </p>
      {/if}
    </section>

    <!-- Host tools --------------------------------------------------------- -->
    <section class="rounded-2xl border border-border bg-surface p-4">
      <h3 class="mb-1 text-sm font-semibold text-fg">
        Extraction tools on this server
      </h3>
      <p class="mb-3 text-xs text-muted">
        External binaries the extractors shell out to. A missing tool disables
        only the capability that needs it; agents report their own tools
        separately on the Agents page. A version shown in
        <span class="text-warn">amber</span> is below the
        minimum Filearr recommends — still working, but hover it for what that
        costs.
      </p>
      <ScrollRegion label="Extraction tools on this server table">
        <table class="w-full min-w-[36rem] text-left text-xs">
          <caption class="sr-only">Extraction tools on this server</caption>
          <thead class="text-muted">
            <tr><th scope="col" class="py-1 pr-4 font-medium">Tool</th><th scope="col" class="py-1 pr-4 font-medium">Used for</th><th scope="col" class="py-1 pr-4 font-medium">Version</th><th scope="col" class="py-1 font-medium">Path</th></tr>
          </thead>
          <tbody>
            {#each about.host_tools as t (t.name)}
              {@const cell = toolCell(t)}
              <tr class="border-t border-border">
                <td class="py-1.5 pr-4">
                  {@render ext(t.url, t.name)}
                </td>
                <td class="py-1.5 pr-4 text-muted">{t.purpose}</td>
                <td class="py-1.5 pr-4 font-mono {TONE[cell.tone]}" title={cell.hint ?? ""}>{cell.text}</td>
                <td class="py-1.5 font-mono break-all text-muted">{t.path ?? "—"}</td>
              </tr>
            {/each}
          </tbody>
        </table>
      </ScrollRegion>
    </section>

    <!-- Agent fleet -------------------------------------------------------- -->
    {#if about.agents}
      <section class="rounded-2xl border border-border bg-surface p-4">
        <h3 class="mb-1 text-sm font-semibold text-fg">
          Agent fleet ({about.agents.total})
        </h3>
        <p class="mb-3 text-xs text-muted">
          Which agent build each enrolled machine is running — a rollout that has
          not finished shows as more than one row.
        </p>
        {#if about.agents.error}
          <p class="text-xs text-danger">{about.agents.error}</p>
        {:else if about.agents.versions.length === 0}
          <p class="text-xs text-muted">No agents enrolled.</p>
        {:else}
          <ScrollRegion label="Agent versions table">
            <table class="w-full min-w-[20rem] text-left text-xs">
              <caption class="sr-only">Agent versions</caption>
              <thead class="text-muted">
                <tr><th scope="col" class="py-1 pr-4 font-medium">Agent version</th><th scope="col" class="py-1 font-medium">Agents</th></tr>
              </thead>
              <tbody>
                {#each about.agents.versions as v (v.version ?? "unknown")}
                  <tr class="border-t border-border">
                    <td class="py-1.5 pr-4 font-mono {v.version ? 'text-fg' : 'text-muted'}">
                      {v.version ?? "unknown (never reported)"}
                    </td>
                    <td class="py-1.5 text-muted">{v.count}</td>
                  </tr>
                {/each}
              </tbody>
            </table>
          </ScrollRegion>
        {/if}
      </section>
    {/if}

    <!-- Embedding model ---------------------------------------------------- -->
    {@const e = about.embedding}
    <section class="rounded-2xl border border-border bg-surface p-4">
      <h3 class="mb-1 text-sm font-semibold text-fg">
        Semantic-search embedding model
      </h3>
      <p class="mb-3 text-xs text-muted">
        {embeddingSummary(e).text}. {e.license_note}
      </p>
      <ScrollRegion label="Embedding model details table">
        <table class="w-full min-w-[32rem] text-left text-xs">
          <caption class="sr-only">Embedding model details</caption>
          <tbody>
            <tr class="border-t border-border">
              <th scope="row" class="font-normal w-48 py-1.5 pr-4 text-muted">Model</th>
              <td class="py-1.5 text-fg">{e.name} · {e.dimensions} dimensions</td>
            </tr>
            <tr class="border-t border-border">
              <th scope="row" class="font-normal py-1.5 pr-4 text-muted">Hugging Face repository</th>
              <td class="py-1.5 break-all">
                {@render ext(e.model_url, e.repo)}
                <span class="text-muted"> · {e.file}</span>
              </td>
            </tr>
            <tr class="border-t border-border">
              <th scope="row" class="font-normal py-1.5 pr-4 text-muted">Cached revision</th>
              <td class="py-1.5 break-all">
                {#if e.revision}
                  {@render ext(e.revision_url, shortSha(e.revision), "font-mono", e.revision)}
                  <span class="text-muted"> — the exact upstream commit these weights came from</span>
                {:else}
                  <span class="text-muted">not downloaded</span>
                {/if}
              </td>
            </tr>
            <tr class="border-t border-border">
              <th scope="row" class="font-normal py-1.5 pr-4 text-muted">Cached file</th>
              <td class="py-1.5 break-all">
                {#if e.downloaded}
                  <span class="text-fg">{formatBytes(e.size)}</span>
                  {#if e.path}<span class="font-mono text-muted"> · {e.path}</span>{/if}
                {:else}
                  <span class="text-muted">nothing cached{e.cache_dir ? ` under ${e.cache_dir}` : ""}</span>
                {/if}
              </td>
            </tr>
            <tr class="border-t border-border">
              <th scope="row" class="font-normal py-1.5 pr-4 text-muted">
                <span
                  class="cursor-help underline decoration-dotted decoration-border-strong underline-offset-2"
                  title="When THIS machine downloaded the file. The model's publication date is not shown because determining it would mean calling Hugging Face, and this page makes no outbound requests. Use the revision link for exact provenance.">
                  Downloaded here
                </span>
              </th>
              <td class="py-1.5 {e.downloaded_at ? 'text-fg' : 'text-muted'}">
                {e.downloaded_at ? formatWhen(e.downloaded_at) : "never"}
              </td>
            </tr>
          </tbody>
        </table>
      </ScrollRegion>
    </section>
  {/if}
</div>
