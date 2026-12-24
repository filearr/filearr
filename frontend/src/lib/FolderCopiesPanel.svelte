<script lang="ts">
  // "Is this folder kept elsewhere too?": the counts first, then the files that
  // exist nowhere else, because those decide whether the folder can go.
  import { folderCopies, errorMessage, type FolderCopies } from "./api";
  import { copiesHeadline, copiesNotes } from "./folderCopies";
  import { fmtBytes } from "./format";
  import { latest } from "./latest";
  import { onDestroy } from "svelte";
  import { Button, StateBlock } from "./ui";

  let { libraryId, path, onOpen, onClose }: {
    libraryId: string;
    path: string;
    onOpen: (id: string) => void;
    onClose: () => void;
  } = $props();

  let result = $state<FolderCopies | null>(null);
  let error = $state("");
  const loader = latest((signal, lib: string, p: string) => folderCopies(lib, p, signal));
  onDestroy(() => loader.cancel());

  async function load(lib: string, p: string) {
    result = null;
    error = "";
    try {
      const r = await loader.run(lib, p);
      if (r !== undefined) result = r;
    } catch (e) {
      error = errorMessage(e, { verb: "compare this folder" });
    }
  }
  $effect(() => {
    void load(libraryId, path);
  });

  const notes = $derived(result ? copiesNotes(result) : []);
  const inFolder = (rel: string) => (path ? rel.slice(path.length + 1) : rel);
</script>

<section class="mt-3 border-t border-border pt-3" aria-label="Copies elsewhere">
  <div class="flex items-start gap-3">
    <div class="min-w-0 grow" aria-live="polite">
      {#if result}
        <p class="font-medium">{copiesHeadline(result)}</p>
        {#each notes as note}
          <p class="mt-0.5 max-w-prose text-sm text-muted">{note}</p>
        {/each}
      {:else if error}
        <StateBlock state="error" message={error} onRetry={() => load(libraryId, path)} />
      {:else}
        <p class="text-sm text-muted">Comparing this folder with all other files…</p>
      {/if}
    </div>
    <Button size="sm" class="shrink-0" onclick={onClose}>Close</Button>
  </div>
  {#if result && result.largest_only_here.length}
    <h3 class="mt-3 text-sm font-semibold">
      {result.only_here > result.largest_only_here.length
        ? `The ${result.largest_only_here.length} largest files that are only here`
        : "Files that are only here"}
    </h3>
    <ul class="mt-1 max-h-80 divide-y divide-border overflow-y-auto text-sm">
      {#each result.largest_only_here as f (f.id)}
        <li>
          <button type="button" class="flex w-full gap-3 py-1.5 text-left hover:bg-surface-3" onclick={() => onOpen(f.id)}>
            <span class="min-w-0 grow break-words">{inFolder(f.rel_path)}</span>
            <span class="shrink-0 tabular-nums text-muted">{fmtBytes(f.size)}</span>
          </button>
        </li>
      {/each}
    </ul>
  {/if}
</section>
