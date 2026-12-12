<script lang="ts">
  // Jobs page "Optional features" card: which optional subsystems are actually
  // ON right now, and where each one is turned on.
  //
  // WHY (live 2026-08-09): operators ran the semantic/chunking on-demand
  // maintenance tasks, each returned in 0 s, and nothing said why — the
  // features behind them were simply disabled. The queue stores no task
  // result, so the honest fix is to show the gate state up front.
  //
  // READ-ONLY on purpose: env-backed gates only take effect on restart, so a
  // toggle here would appear to work and silently not.
  import { systemFeatures, friendlyError, type SystemFeature } from "./api";
  import { StateBlock } from "./ui";

  // `settled` (bindable): the feature list loaded or failed. Jobs → System
  // mounts the panels below this one only then, so this card growing to its
  // real height never pushes them down (CLS).
  let { settled = $bindable(false) }: { settled?: boolean } = $props();

  let features = $state<SystemFeature[]>([]);
  let error = $state("");
  let loaded = $state(false);

  $effect(() => {
    void (async () => {
      try {
        features = (await systemFeatures()).features;
      } catch (e) {
        error = friendlyError(e, "load feature state");
      } finally {
        loaded = true;
        settled = true;
      }
    })();
  });

  const ON = "bg-ok-bg text-ok";
  const OFF = "bg-surface-3 text-muted";

  /** The pill: a plain on/off for boolean gates, "3 of 12 libraries" for the
   *  per-library opt-ins, and the value itself where the feature IS a value. */
  function pill(f: SystemFeature): { text: string; cls: string } {
    if (f.value_gb != null)
      return {
        text: f.value_gb > 0 ? `${f.value_gb} GB` : "off",
        cls: f.value_gb > 0 ? ON : OFF,
      };
    if (f.scope === "libraries" && (f.count ?? 0) > 0)
      return { text: `${f.count} of ${f.total} libraries`, cls: ON };
    return { text: f.enabled ? "on" : "off", cls: f.enabled ? ON : OFF };
  }
</script>

<section class="rounded-2xl border border-border bg-surface p-4">
  <div class="mb-1 flex items-center gap-2">
    <h3
      class="mr-auto text-sm font-semibold text-fg"
      title="Optional subsystems and their current state. A maintenance task whose feature is off finishes instantly without doing anything — this card is where you find out why.">
      Optional features
    </h3>
  </div>
  <p class="mb-3 text-xs text-muted">
    Read-only. Environment settings apply at startup, so changing one needs a
    restart of the app and worker; per-library toggles apply immediately.
  </p>

  {#if error}
    <p class="text-sm text-danger">{error}</p>
  {:else if !loaded}
    <!-- Holds a screenful while loading (as Jobs → Queues' first load): the
         list's height depends on the install, so instead of guessing it this
         keeps everything below off-screen until it lands — nothing visible
         moves when the card takes its real height. -->
    <StateBlock state="loading" compact message="Loading feature state…" reserve="min-h-svh" />
  {:else if features.length === 0}
    <p class="text-sm text-muted">No feature state reported.</p>
  {:else}
    <div class="space-y-1.5">
      {#each features as f (f.key)}
        {@const p = pill(f)}
        <div class="flex flex-wrap items-baseline gap-2 text-xs">
          <span
            class="w-56 cursor-help font-medium text-fg underline decoration-dotted decoration-border-strong underline-offset-2"
            title={f.detail}>{f.title}</span>
          <span class="rounded-full px-1.5 py-0.5 text-2xs font-medium {p.cls}">{p.text}</span>
          {#if f.scope === "libraries"}
            <span class="text-muted">per-library toggle in Libraries → library settings</span>
          {:else if f.env}
            <span class="text-muted">
              env: <code class="font-mono text-muted">{f.env}</code>
              <span
                class="cursor-help"
                title="Set it in ~/.config/filearr/env.overrides on a Proxmox deploy, or as the container template variable; then restart the app and worker.">
                — set via <code class="font-mono">~/.config/filearr/env.overrides</code> on a
                Proxmox deploy, or the container template variable</span>
            </span>
          {/if}
        </div>
      {/each}
    </div>
  {/if}
</section>
