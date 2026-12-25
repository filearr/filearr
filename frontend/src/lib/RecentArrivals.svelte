<script lang="ts">
  // What came into the catalog lately: one line per day and folder, newest first.
  import { onDestroy } from "svelte";
  import { arrivals, errorMessage, type ArrivalGroup } from "./api";
  import { byDay, mergeArrivals } from "./arrivals";
  import { fmtBytes } from "./format";
  import { latest } from "./latest";
  import { browseHash } from "./routes";
  import Thumb from "./Thumb.svelte";
  import { Alert, Button, StateBlock } from "./ui";

  let { library }: { library: string } = $props();

  let groups = $state<ArrivalGroup[] | null>(null);
  let next = $state<string | null>(null);
  let error = $state("");
  let loading = $state(false);
  const loader = latest((signal, lib: string, before: string | null) => arrivals(lib, before, signal));
  onDestroy(() => loader.cancel());

  async function load(lib: string, before: string | null) {
    loading = true;
    error = "";
    if (before === null) groups = null;
    try {
      const r = await loader.run(lib, before);
      if (r === undefined) return;
      groups = before === null ? r.groups : mergeArrivals(groups ?? [], r.groups);
      next = r.next_before;
    } catch (e) {
      error = errorMessage(e);
    }
    loading = false;
  }
  $effect(() => {
    void load(library, null);
  });

  const days = $derived(byDay(groups ?? []));
  const dayName = (d: string) =>
    new Date(`${d}T12:00:00`).toLocaleDateString(undefined, { weekday: "long", year: "numeric", month: "long", day: "numeric" });
</script>

{#if error && !groups}
  <StateBlock class="mt-6" state="error" message={error} onRetry={() => load(library, null)} />
{:else if !groups}
  <StateBlock class="mt-6" state="loading" />
{:else if groups.length === 0}
  <StateBlock class="mt-6" state="empty" message="Nothing here yet. Scan a library to fill it." />
{:else}
  <p class="mt-4 text-sm text-muted">When a scan first saw the files, whatever date they carry themselves.</p>
  {#each days as d (d.day)}
    <h3 class="mt-5 text-sm font-semibold">{dayName(d.day)} <span class="font-normal text-muted">{d.files.toLocaleString()} {d.files === 1 ? "file" : "files"}, {fmtBytes(d.bytes)}</span></h3>
    <ul class="mt-1 divide-y divide-border">
      {#each d.groups as g (`${g.library_id}/${g.folder}`)}
        <li>
          <a class="flex items-center gap-3 py-2 hover:bg-surface-3" href={browseHash(g.library_id, g.folder)}>
            <Thumb id={g.item_id} category={g.category} filename={g.filename} size="h-9 w-9" />
            <span class="min-w-0 grow">
              <span class="block break-words font-medium">{g.folder || g.library}</span>
              <span class="block break-words text-xs text-muted">{g.library}: {g.filename}{g.files > 1 ? ` and ${(g.files - 1).toLocaleString()} more` : ""}</span>
            </span>
            <span class="shrink-0 text-xs tabular-nums text-muted">{fmtBytes(g.bytes)}</span>
          </a>
        </li>
      {/each}
    </ul>
  {/each}
  {#if error}<Alert tone="danger" class="mt-3">{error}</Alert>{/if}
  {#if next}
    <Button class="mt-4" disabled={loading} onclick={() => load(library, next)}>{loading ? "Loading…" : "Show earlier files"}</Button>
  {/if}
{/if}
