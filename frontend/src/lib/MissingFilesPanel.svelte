<script lang="ts">
  // Files of this folder that the scan no longer finds: what is known about them, the
  // button that takes them out of the catalog, and the removals that can be undone.
  import { onDestroy } from "svelte";
  import { missingFiles, removeMissing, undoRemoval, errorMessage, type MissingFiles, type RemovalInfo } from "./api";
  import { fmtBytes, fmtDate } from "./format";
  import { latest } from "./latest";
  import { missingHeadline, missingNotes, removalDetails } from "./missingFiles";
  import { Alert, Button, StateBlock, confirm } from "./ui";
  import { toast } from "./ui/toast.svelte";

  let { libraryId, path, onChanged, onClose }: {
    libraryId: string;
    path: string;
    onChanged: () => void;
    onClose: () => void;
  } = $props();

  let result = $state<MissingFiles | null>(null);
  let error = $state("");
  let actionError = $state("");
  let busy = $state(false);
  const loader = latest((signal, lib: string, p: string) => missingFiles(lib, p, signal));
  onDestroy(() => loader.cancel());

  async function load(lib: string, p: string) {
    result = null;
    error = "";
    actionError = "";
    try {
      const r = await loader.run(lib, p);
      if (r !== undefined) result = r;
    } catch (e) {
      error = errorMessage(e, { verb: "look for missing files" });
    }
  }
  $effect(() => {
    void load(libraryId, path);
  });

  const files = (n: number) => `${n.toLocaleString()} ${n === 1 ? "file" : "files"}`;

  async function act(work: () => Promise<string>, verb: string) {
    busy = true;
    actionError = "";
    try {
      toast(await work(), { tone: "ok" });
      onChanged();
      await load(libraryId, path);
    } catch (e) {
      // The numbers on screen may be the reason: show new ones beside the message.
      await load(libraryId, path);
      actionError = errorMessage(e, { verb });
    } finally {
      busy = false;
    }
  }

  async function remove() {
    const r = result;
    if (!r) return;
    // The question names a folder; a click must not remove another one's files.
    const lib = libraryId;
    const folder = path;
    const ok = await confirm({
      title: `Remove ${files(r.files)} from the catalog?`,
      message: folder ? `Missing files in “${folder}” and the folders below it.` : "Missing files in the whole library.",
      details: removalDetails(r),
      confirmLabel: "Remove from catalog",
      tone: "danger",
    });
    if (!ok) return;
    await act(async () => {
      const done = await removeMissing(lib, folder, r.seen_at);
      return `Removed ${files(done.files)}. You can undo it until ${fmtDate(done.deleted_after)}.`;
    }, "remove these files");
  }

  const undo = (x: RemovalInfo) =>
    act(async () => `${files((await undoRemoval(libraryId, x.id)).files)} back in the catalog, as missing.`, "undo this");
</script>

<section class="mt-3 border-t border-border pt-3" aria-label="Missing files">
  <div class="flex items-start gap-3">
    <div class="min-w-0 grow" aria-live="polite">
      {#if result}
        <p class="font-medium">{missingHeadline(result)}</p>
        {#each missingNotes(result) as note}
          <p class="mt-0.5 max-w-prose text-sm text-muted">{note}</p>
        {/each}
      {:else if error}
        <StateBlock state="error" message={error} onRetry={() => load(libraryId, path)} />
      {:else}
        <p class="text-sm text-muted">Looking for missing files…</p>
      {/if}
    </div>
    <Button size="sm" class="shrink-0" onclick={onClose}>Close</Button>
  </div>
  {#if actionError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (actionError = "")}>{actionError}</Alert>
  {/if}
  {#if result?.warning_open}
    <Alert tone="warn" class="mt-2">
      Very many files of this library changed at once. Look at the warning on the
      <a class="underline" href="#/health">Health page</a> first: a disk that is not there looks the same as deleted files.
    </Alert>
  {:else if result && result.files > 0}
    <Button size="sm" variant="danger" class="mt-2" disabled={busy} onclick={remove}>Remove from catalog…</Button>
  {/if}
  {#if result?.removals.length}
    <h3 class="mt-3 text-sm font-semibold">Removed from this library</h3>
    <ul class="mt-1 divide-y divide-border text-sm">
      {#each result.removals as x (x.id)}
        <li class="flex flex-wrap items-center gap-x-3 gap-y-1 py-1.5">
          <span class="min-w-0 grow break-words">
            {x.folder || "Whole library"}
            <span class="text-muted">{files(x.files)}, {fmtBytes(x.bytes)}, on {fmtDate(x.removed_at)}</span>
          </span>
          <span class="shrink-0 text-xs text-muted">until {fmtDate(x.deleted_after)}</span>
          <Button size="sm" class="shrink-0" disabled={busy} aria-label="Undo the removal of {x.folder || 'the whole library'}" onclick={() => undo(x)}>Undo</Button>
        </li>
      {/each}
    </ul>
  {/if}
</section>
