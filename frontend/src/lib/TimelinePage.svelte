<script lang="ts">
  import { cachedLibraries } from "./configCache";
  import { onDestroy, onMount } from "svelte";
  import { latest } from "./latest";
  import {
    timeline,
    type TimelineResponse,
    type TimelineBucket,
    type Library,
    errorMessage,
  } from "./api";
  import { encodeSearchHash } from "./searchparams";
  import { UNDATED_BEFORE, bucketLabel, compactCount, fillTimeline, splitUndated } from "./timelineFill";
  import RecentArrivals from "./RecentArrivals.svelte";
  import { Alert, RefreshCue, Select, StateBlock } from "./ui";

  // ------------------------------------------------------------------ //
  // P3-T14 — timeline browsing. A date histogram over item mtime (month //
  // or year), rendered as clickable bars (no chart dependency). Clicking //
  // a bar applies an mtime range filter in Search; the "invalid dates"  //
  // bar (future-suspect mtimes, FIX-3) filters mtime beyond +48h.       //
  //                                                                    //
  // B38: buckets are UTC calendar periods (backend date_trunc in UTC)  //
  // and the click range is that same UTC window, so labels stay UTC    //
  // and the caption says so. Gaps are zero-filled (timelineFill.ts).   //
  // The backend EXCLUDES sidecars (sidecar_of set) to match Search's   //
  // default visibility, so totals here are lower than the Libraries    //
  // page "Items" column, which counts them — the caption says that too.//
  // ------------------------------------------------------------------ //

  let bucket = $state<"month" | "year">("year");
  let library = $state("");
  // Two questions about time: which date do files carry, and when did they come in.
  let view = $state<"dates" | "added">("dates");
  let libs = $state<Library[]>([]);
  let data = $state<TimelineResponse | null>(null);
  // The bucket and library `data` was fetched for. Labels and bar links read
  // these, not the controls, so bars on screen always describe themselves.
  let shownBucket = $state<"month" | "year">("year");
  let shownLibrary = $state("");
  let error = $state("");
  let loading = $state(false);

  const split = $derived(splitUndated(data?.buckets ?? []));
  const filled = $derived(fillTimeline(split.dated, shownBucket));
  // The two special bars are clipped to this scale, never part of it: they say
  // "look here", and one of them must not flatten the real ones.
  const maxCount = $derived(Math.max(1, ...split.dated.map((b) => b.count)));

  // Last-request-wins: flipping bucket/library aborts the older histogram.
  const timelineLoader = latest((signal, b: "month" | "year", lib: string) =>
    timeline(b, lib, signal),
  );
  onDestroy(() => timelineLoader.cancel());

  async function load() {
    error = "";
    loading = true;
    const b = bucket;
    const lib = library;
    try {
      const r = await timelineLoader.run(b, lib);
      if (r === undefined) return;
      data = r;
      shownBucket = b;
      shownLibrary = lib;
      loading = false;
    } catch (e) {
      error = errorMessage(e);
      // A failed refresh of the same view keeps its histogram (with an Alert);
      // after a bucket/library change the old bars would sit under controls
      // that no longer describe them, so drop them for the error block.
      if (b !== shownBucket || lib !== shownLibrary) data = null;
      loading = false;
    }
  }

  const label = (b: TimelineBucket): string => bucketLabel(b.start_epoch, shownBucket);
  const items = (n: number): string => `${n.toLocaleString()} item${n === 1 ? "" : "s"}`;

  // Clicking a bucket bar navigates to Search with the bucket's [start, end)
  // mtime window (end is exclusive, so lte = end_epoch - 1 inclusive).
  function openBucket(b: TimelineBucket) {
    const params: Record<string, string> = {
      mtime_gte: String(b.start_epoch),
      mtime_lte: String(b.end_epoch - 1),
    };
    if (shownLibrary) params.library = shownLibrary;
    location.hash = encodeSearchHash(params);
  }

  // The "invalid dates" bar: items whose mtime is more than 48h in the future.
  function openInvalid() {
    if (!data) return;
    const params: Record<string, string> = { mtime_gte: String(data.invalid_mtime_gte) };
    if (shownLibrary) params.library = shownLibrary;
    location.hash = encodeSearchHash(params);
  }

  // Items dated 1971 or earlier: the date was lost or never set.
  function openUndated() {
    const params: Record<string, string> = { mtime_lte: String(UNDATED_BEFORE - 1) };
    if (shownLibrary) params.library = shownLibrary;
    location.hash = encodeSearchHash(params);
  }

  function barHeight(count: number): number {
    // Linear scale to a 160px track, with a small floor so a 1-count bar is
    // still visible/clickable.
    return Math.min(160, Math.max(4, Math.round((count / maxCount) * 160)));
  }

  onMount(() => {
    void load();
    // Non-fatal when it fails: the filter just stays empty (all libraries).
    cachedLibraries().then((l) => (libs = l), () => {});
  });
</script>

<div>
  <div class="flex flex-wrap items-center gap-3">
    <h2 class="text-lg font-semibold">Timeline</h2>
    <span class="grow"></span>
    <!-- Kit controls fill their parent, so the select sits in a sizing wrapper. -->
    <div class="flex items-center gap-1 text-sm text-muted">
      <span aria-hidden="true">Library</span>
      <div>
        <Select size="sm" bind:value={library} onchange={load} aria-label="Filter by library">
          <option value="">All libraries</option>
          {#each libs as l (l.id)}<option value={l.id}>{l.name}</option>{/each}
        </Select>
      </div>
    </div>
    <!-- Segment toggles (bespoke chrome, not action buttons). -->
    <div class="flex gap-1" role="group" aria-label="View">
      {#each [["dates", "By file date"], ["added", "Recently added"]] as [v, name] (v)}
        <button
          type="button"
          class="rounded-control px-3 py-1 text-sm {view === v
            ? 'bg-accent text-accent-fg'
            : 'border border-border-strong text-muted hover:text-fg'}"
          aria-pressed={view === v}
          onclick={() => (view = v as "dates" | "added")}>{name}</button>
      {/each}
    </div>
    {#if view === "dates"}
    <div class="flex gap-1" role="group" aria-label="Bucket size">
      {#each ["year", "month"] as b (b)}
        <button
          type="button"
          class="rounded-control px-3 py-1 text-sm {bucket === b
            ? 'bg-accent text-accent-fg'
            : 'border border-border-strong text-muted hover:text-fg'}"
          aria-pressed={bucket === b}
          onclick={() => { bucket = b as "month" | "year"; load(); }}>{b}</button>
      {/each}
    </div>
    {/if}
  </div>

  {#if view === "added"}
    <RecentArrivals {library} />
  {:else}
  {#if error && data}
    <!-- A failed refresh keeps the last histogram on screen. -->
    <Alert tone="danger" class="mt-4" onDismiss={() => (error = "")}>{error}</Alert>
  {/if}

  {#if error && !data}
    <StateBlock class="mt-6" state="error" message={error} onRetry={load} />
  {:else if loading && !data}
    <StateBlock class="mt-6" state="loading" />
  {:else if data && !data.buckets.length && !data.invalid_count}
    <StateBlock
      class="mt-6"
      state="empty"
      message="No dated items to chart yet. Scan a library (or pick another one) to fill the timeline." />
  {:else if data}
    <p class="mt-4 text-sm text-muted">
      Click a bar to filter Search by that period. Periods are UTC calendar {shownBucket}s.
      {#if loading}<span class="ml-1" role="status">Updating…</span>{/if}
    </p>
    <p class="mt-1 text-xs text-muted">
      Sidecar files (.nfo, .xmp, artwork) are not counted, so totals are lower than the Libraries page.
      {#if filled.sparse}Empty periods are not drawn: the date range is too wide.{/if}
    </p>
    <!-- Bars: a horizontally-scrolling row of clickable columns. Each bar's
         height is proportional to its item count; labels sit beneath. A
         refresh keeps the old bars on screen, marked busy. -->
    <div
      class="relative mt-3 overflow-x-auto rounded-control border border-border p-4"
      aria-busy={loading}>
      <RefreshCue active={loading} />
      <div class="flex items-end gap-1" style="min-height: 200px;">
        {#if split.undated}
          <button
            type="button"
            class="group mr-4 flex shrink-0 flex-col items-center justify-end"
            style="width: 48px;"
            title={`${items(split.undated)} dated 1971 or earlier: the real date is not known`}
            onclick={openUndated}>
            <span class="mb-1 text-2xs tabular-nums text-muted">{compactCount(split.undated)}</span>
            <div
              class="w-6 rounded-t bg-border-strong group-hover:bg-accent"
              style={`height: ${barHeight(split.undated)}px;`}></div>
            <span class="mt-1 text-2xs whitespace-nowrap text-muted">no date</span>
          </button>
        {/if}
        {#each filled.buckets as b (b.start_epoch)}
          {#if b.count}
            <button
              type="button"
              class="group flex shrink-0 flex-col items-center justify-end"
              style="width: 32px;"
              title={`${label(b)} (UTC): ${items(b.count)}`}
              onclick={() => openBucket(b)}>
              <!-- Named by its content, not aria-label: the visible "5K" and
                   period label must be part of the accessible name (axe
                   label-content-name-mismatch); the exact count is sr-only. -->
              <span aria-hidden="true" class="mb-1 text-2xs tabular-nums text-muted group-hover:text-accent-text"
                >{compactCount(b.count)}</span>
              <div
                class="w-5 rounded-t bg-accent/60 group-hover:bg-accent"
                style={`height: ${barHeight(b.count)}px;`}></div>
              <span class="mt-1 w-8 -rotate-45 origin-top-left text-2xs whitespace-nowrap text-muted"
                >{label(b)}</span><span class="sr-only"> UTC, {items(b.count)}</span>
            </button>
          {:else}
            <!-- An empty period: holds its place on the axis, nothing to open. -->
            <div
              class="flex shrink-0 flex-col items-center justify-end"
              style="width: 32px;"
              title={`${label(b)} (UTC): no items`}>
              <div class="h-px w-5 bg-border"></div>
              <span class="mt-1 w-8 -rotate-45 origin-top-left text-2xs whitespace-nowrap text-muted"
                >{label(b)}</span>
            </div>
          {/if}
        {/each}
        {#if data.invalid_count}
          <!-- Future-suspect (invalid) mtimes, surfaced as a separate danger bar. -->
          <button
            type="button"
            class="group ml-4 flex shrink-0 flex-col items-center justify-end"
            style="width: 40px;"
            title={`${items(data.invalid_count)} with a suspect future date`}
            onclick={openInvalid}>
            <span class="mb-1 text-2xs tabular-nums text-danger">{compactCount(data.invalid_count)}</span>
            <div
              class="w-6 rounded-t bg-danger/50 group-hover:bg-danger"
              style={`height: ${barHeight(data.invalid_count)}px;`}></div>
            <span class="mt-1 text-2xs text-danger">invalid</span>
          </button>
        {/if}
      </div>
    </div>
  {/if}
{/if}
</div>
