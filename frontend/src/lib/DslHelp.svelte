<script lang="ts">
  // FIX-12 (Item B) — expandable "Query syntax" help, shared by the Search page
  // and the Custom-reports builder. Content comes from ./dslHelp (one source of
  // truth, backend-verified against the real parser). Chips INSERT their example
  // into the caller's query box via `onInsert`. Collapsed by default; the chevron
  // toggle matches the Filters/Saved panels' existing style.
  // P6 (A2): the sections shown depend on `context` — Search lists only the
  // operators searchDsl.ts translates; Reports keep the full grammar.
  import { dslSectionsFor } from "./dslHelp";

  let {
    onInsert,
    context = "search",
  }: { onInsert: (frag: string) => void; context?: "search" | "reports" } = $props();

  let open = $state(false);
  const sections = $derived(dslSectionsFor(context));
</script>

<div class="mt-2">
  <button
    type="button"
    class="flex items-center gap-1 text-sm text-muted hover:text-fg"
    aria-expanded={open}
    onclick={() => (open = !open)}
  >
    <span>Query syntax</span>
    <span aria-hidden="true">{open ? "▲" : "▾"}</span>
  </button>

  {#if open}
    <div class="mt-2 rounded-lg border border-border p-3">
      <p class="text-xs text-muted">
        Combine free text with <code class="font-mono">key:value</code> filters —
        everything is ANDed. Click an example to add it to your query.
      </p>
      <div class="mt-3 grid gap-3 sm:grid-cols-2">
        {#each sections as sec (sec.title)}
          {@const blocked = context === "reports" && !!sec.searchOnly}
          <div>
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-mono text-sm font-medium">{sec.title}</span>
              {#if sec.searchOnly}
                <span
                  class="rounded-full bg-surface-3 px-2 py-0.5 text-2xs text-muted"
                >{context === "reports" ? "not supported in reports" : "search only"}</span>
              {/if}
            </div>
            <p class="mt-0.5 text-xs text-muted">{sec.body}</p>
            <div class="mt-1 flex flex-wrap gap-1.5">
              {#each sec.examples as ex (ex.q)}
                <button
                  type="button"
                  class="rounded-full border border-border-strong px-2 py-0.5 font-mono text-xs hover:border-accent hover:text-accent-text disabled:cursor-not-allowed disabled:opacity-40"
                  title={blocked
                    ? "Fuzzy terms are not supported in reports"
                    : (ex.note ?? `Insert ${ex.q}`)}
                  disabled={blocked}
                  onclick={() => onInsert(ex.q)}
                >{ex.q}</button>
              {/each}
            </div>
          </div>
        {/each}
      </div>
    </div>
  {/if}
</div>
