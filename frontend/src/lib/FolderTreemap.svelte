<script lang="ts">
  // IN-T3 — folder treemap: an inline-SVG, drill-down view of where the bytes
  // are. Rendered as an alternate MODE of the Reports page's `largest_folders`
  // report, not a fork of it: the canned report, its columns and its exports are
  // untouched, and this component owns nothing but its own drill state.
  //
  // Why this exists at all: `largest_folders` is a flat global top-N across every
  // depth, so "media/movies", "media/movies/2019" and "media" all compete in one
  // list and the same bytes are counted at several levels. That is fine as a
  // table and useless as a picture. `GET /reports/folder-tree` answers one level
  // at a time — direct children only — which is hierarchical by construction and
  // keeps each request small no matter how large the catalogue is.
  //
  // No chart dependency (house rule): the layout math lives in ./treemap.ts,
  // DOM-free and unit-tested; this file is the renderer.
  import { onDestroy, onMount, untrack } from "svelte";
  import { latest } from "./latest";
  import {
    folderTree,
    type FolderTreeChild,
    type FolderTreeResponse,
    errorMessage,
  } from "./api";
  import { gotoBrowse } from "./routes";
  import { RefreshCue, StateBlock } from "./ui";
  import {
    fmtBytes,
    labelColor,
    partitionDrawable,
    rampColor,
    rootColor,
    squarify,
    truncateLabel,
    type TreemapRect,
  } from "./treemap";

  let {
    libraryId = "",
    limit = 100,
  }: {
    /** Pins the starting library (the Reports page's library filter). Empty =
     *  start at the all-libraries root, where each cell IS a library. */
    libraryId?: string;
    limit?: number;
  } = $props();

  // One crumb per drill level. The trail is the state; `level` is derived from
  // its tail, so "go back" is a slice and there is no second source of truth.
  // B39: the trail only changes once the level it names has ARRIVED — load()
  // takes the target trail and commits it together with the data, so a crumb
  // never sits over another level's map.
  type Crumb = { label: string; libraryId: string; parent: string };
  let trail = $state<Crumb[]>([]);
  // The trail the latest load() aimed at, for Retry after a failed drill.
  let target: Crumb[] = [];

  let data = $state<FolderTreeResponse | null>(null);
  let error = $state("");
  let loading = $state(false);
  // The cell under the pointer / keyboard focus — drives the caption line. The
  // SVG <title> gives the native tooltip; this gives a stable, always-visible
  // readout that does not require hovering to discover the numbers.
  let hovered = $state<string | null>(null);

  const levelOf = (t: Crumb[]): Crumb =>
    t.length ? t[t.length - 1] : { label: "All libraries", libraryId, parent: "" };
  const level = $derived<Crumb>(levelOf(trail));

  // The drawing surface is a fixed viewBox scaled by CSS — the layout is
  // resolution-independent, so no ResizeObserver and no re-layout on resize.
  const VW = 1000;
  const VH = 520;
  const GAP = 2; // inset per cell, so borders read as separation not as area

  // Last-request-wins: a fast drill/back aborts the older level's walk, so a
  // slow parent level cannot land over the child the user is now looking at.
  const treeLoader = latest((signal, opts: { libraryId?: string; parent?: string; limit: number }) =>
    folderTree(opts, signal),
  );
  onDestroy(() => treeLoader.cancel());

  async function load(next: Crumb[]) {
    error = "";
    loading = true;
    target = next;
    const lvl = levelOf(next);
    try {
      const r = await treeLoader.run({
        libraryId: lvl.libraryId || undefined,
        parent: lvl.parent || undefined,
        limit,
      });
      if (r === undefined) return;
      trail = next;
      data = r;
      hovered = null;
      loading = false;
    } catch (e) {
      // A failed drill keeps the current level (and its crumbs) on screen;
      // Retry re-aims at the level that failed.
      error = errorMessage(e);
      loading = false;
    }
  }

  // A library-filter change from the parent page resets the drill entirely: a
  // trail built inside library A is meaningless once the page is showing B.
  // ``untrack`` is load-bearing here — this block writes `trail`/`data` and
  // load() reads state synchronously, so without it this effect would subscribe
  // to the very state it writes and re-run on every drill.
  // untrack() at init as well: reading a prop here is a deliberate one-time
  // snapshot of "what we last loaded for", not a reactive dependency.
  let lastLibraryId = untrack(() => libraryId);
  $effect(() => {
    const lib = libraryId;
    untrack(() => {
      if (lib === lastLibraryId) return;
      lastLibraryId = lib;
      // The old library's map and crumbs must not linger under the new filter.
      trail = [];
      data = null;
      load([]);
    });
  });

  onMount(() => void load([]));

  const children = $derived(data?.children ?? []);
  // Root mode = no library pinned anywhere in the trail: each cell is a library,
  // so it gets that library's own stable hue. Inside a library, one hue with a
  // size-graded lightness ramp (see treemap.ts for why not a categorical
  // palette).
  const rootMode = $derived(!level.libraryId);

  // Layout key -> child, so a rect maps back without depending on array order.
  // Composite (library + name + folder) rather than just `folder`: the reserved
  // "." files-here bucket may legitimately share its parent's folder path, and a
  // key collision would silently drop a cell.
  const keyOf = (c: FolderTreeChild): string => `${c.library_id}\u0000${c.name}\u0000${c.folder}`;
  const byKey = $derived(new Map(children.map((c) => [keyOf(c), c] as const)));

  const rects = $derived<TreemapRect[]>(
    squarify(
      children.map((c) => ({ key: keyOf(c), value: c.total_bytes })),
      VW,
      VH,
    ),
  );
  // B39: cells too small to draw (zero-byte included) are listed under the map
  // instead, so every folder the caption counts can be reached and opened.
  const parts = $derived(partitionDrawable(rects));
  const smallChildren = $derived(
    parts.small.map((r) => byKey.get(r.key)).filter((c): c is FolderTreeChild => !!c),
  );

  // Rank by size for the lightness ramp. squarify() already sorts descending, so
  // the rect's own position IS the rank.
  const rankOf = $derived(new Map(rects.map((r, i) => [r.key, i] as const)));

  function fillFor(c: FolderTreeChild): string {
    return rootMode
      ? rootColor(c.library_id)
      : rampColor(c.library_id, rankOf.get(keyOf(c)) ?? 0, Math.max(1, rects.length));
  }

  /** The "." bucket is files sitting directly in this folder — a real quantity
   *  worth seeing on the map, but not a place you can go. */
  const isFilesHere = (c: FolderTreeChild): boolean => c.name === ".";
  const canDrill = (c: FolderTreeChild): boolean => !isFilesHere(c) && c.has_children;

  function drill(c: FolderTreeChild) {
    if (!canDrill(c)) return;
    // The child row carries its own library_id — that is how the all-libraries
    // root hands off to a per-library query on the first drill.
    void load([...trail, { label: c.name, libraryId: c.library_id, parent: c.folder }]);
  }

  function goTo(depth: number) {
    // depth -1 = the root crumb.
    void load(depth < 0 ? [] : trail.slice(0, depth + 1));
  }

  function onCellKey(e: KeyboardEvent, c: FolderTreeChild) {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      drill(c);
    }
  }

  const label = (c: FolderTreeChild): string => (isFilesHere(c) ? "files here" : c.name);

  const caption = $derived.by(() => {
    const c = hovered ? byKey.get(hovered) : null;
    if (!c) return "";
    const where = isFilesHere(c) ? `files directly in ${level.label}` : c.folder || c.name;
    return `${where} — ${fmtBytes(c.total_bytes)}, ${c.file_count.toLocaleString()} file${c.file_count === 1 ? "" : "s"}`;
  });

  const totalBytes = $derived(children.reduce((s, c) => s + c.total_bytes, 0));
</script>

<div>
  <!-- Breadcrumb trail: the way back up. Buttons, not links: this is component
       state, not a route (the Reports page owns the URL). -->
  <nav class="flex flex-wrap items-center gap-1 text-sm" aria-label="Folder trail">
    <button
      type="button"
      class="rounded px-2 py-0.5 hover:bg-surface-3 disabled:opacity-60"
      disabled={!trail.length}
      onclick={() => goTo(-1)}>{libraryId ? "Library root" : "All libraries"}</button>
    {#each trail as c, i (c.parent + i)}
      <span class="text-muted">/</span>
      <button
        type="button"
        class="max-w-[16rem] truncate rounded px-2 py-0.5 hover:bg-surface-3 disabled:opacity-60"
        disabled={i === trail.length - 1}
        title={c.parent}
        onclick={() => goTo(i)}>{c.label}</button>
    {/each}
    <span class="grow"></span>
    {#if level.libraryId}
      <!-- The treemap answers "where are the bytes"; Browse answers "what is in
           there". Handing the current folder straight to the file browser keeps
           the two from being separate expeditions. -->
      <button
        class="rounded-lg border border-border-strong px-2 py-0.5 text-xs"
        onclick={() => gotoBrowse(level.libraryId, level.parent)}>Browse this folder</button>
    {/if}
  </nav>

  {#if error}
    <StateBlock state="error" compact class="mt-3" message={error} onRetry={() => void load(target)} />
  {/if}

  {#if loading && !data}
    <StateBlock state="loading" compact class="mt-3" message="Loading folders…" />
  {:else if data && !children.length}
    <StateBlock state="empty" compact class="mt-3" message="No folders with files here. Go up a level or pick another library." />
  {:else if children.length}
    <p class="mt-2 text-xs text-muted">
      {children.length} folder{children.length === 1 ? "" : "s"} · {fmtBytes(totalBytes)} total ·
      area = size. Click or press Enter on a cell to drill in.
      {#if smallChildren.length}
        {smallChildren.length} too small to draw {smallChildren.length === 1 ? "is" : "are"} listed below the map.
      {/if}
      {#if loading}<span role="status">Loading…</span>{/if}
      {#if data?.truncated}
        <span class="text-warn">
          Only the largest {children.length} were returned — smaller folders are not shown.
        </span>
      {/if}
    </p>

    <!-- Inline SVG. preserveAspectRatio="none" would distort the labels, so the
         viewBox keeps its ratio and the container caps the height. -->
    <div
      class="relative mt-2 overflow-hidden rounded-lg border border-border"
      aria-busy={loading}>
      <RefreshCue active={loading} />
      <svg
        viewBox={`0 0 ${VW} ${VH}`}
        class="block h-auto w-full"
        role="group"
        aria-label={`Folder sizes under ${level.label}`}>
        {#each parts.drawn as r (r.key)}
          {@const c = byKey.get(r.key)}
          {#if c}
            {@const fill = fillFor(c)}
            {@const w = Math.max(0, r.w - GAP)}
            {@const h = Math.max(0, r.h - GAP)}
            {@const name = truncateLabel(label(c), w, 13)}
            {@const size = truncateLabel(fmtBytes(c.total_bytes), w, 11)}
            <!-- Each cell is a focusable button in the a11y tree: tab reaches it,
                 Enter/Space drills. The "." bucket and childless folders are
                 rendered but NOT interactive (aria-disabled + no tabindex), so
                 the keyboard order only contains places you can actually go. -->
            <g
              role="button"
              tabindex={canDrill(c) ? 0 : -1}
              aria-label={`${label(c)}, ${fmtBytes(c.total_bytes)}, ${c.file_count} files${canDrill(c) ? " — open" : ""}`}
              aria-disabled={canDrill(c) ? undefined : true}
              class={canDrill(c) ? "cursor-pointer" : "cursor-default"}
              onclick={() => drill(c)}
              onkeydown={(e) => onCellKey(e, c)}
              onmouseenter={() => (hovered = r.key)}
              onmouseleave={() => { if (hovered === r.key) hovered = null; }}
              onfocus={() => (hovered = r.key)}
              onblur={() => { if (hovered === r.key) hovered = null; }}>
              <!-- Native SVG tooltip: no positioning code, no portal, works on
                   touch-less desktop hover exactly as users expect. -->
              <title>{label(c)} — {fmtBytes(c.total_bytes)} · {c.file_count} files</title>
              <rect
                x={r.x + GAP / 2}
                y={r.y + GAP / 2}
                width={w}
                height={h}
                fill={fill}
                stroke="rgba(0,0,0,0.18)"
                class={hovered === r.key ? "stroke-accent" : undefined}
                stroke-width={hovered === r.key ? 3 : 1}
                rx="2" />
              {#if name}
                <text
                  x={r.x + GAP / 2 + 6}
                  y={r.y + GAP / 2 + 17}
                  font-size="13"
                  font-weight="600"
                  fill={labelColor(fill)}
                  pointer-events="none">{name}</text>
              {/if}
              {#if name && size && h > 38}
                <text
                  x={r.x + GAP / 2 + 6}
                  y={r.y + GAP / 2 + 33}
                  font-size="11"
                  fill={labelColor(fill)}
                  opacity="0.85"
                  pointer-events="none">{size}</text>
              {/if}
            </g>
          {/if}
        {/each}
      </svg>
    </div>

    <!-- Always-present readout: a caption line beats a tooltip for the value a
         user is comparing against, and it keeps the numbers reachable without a
         pointer. Reserved height so hovering does not reflow the page. -->
    <p class="mt-2 min-h-5 truncate text-xs text-muted">{caption}</p>

    {#if smallChildren.length}
      <!-- B39 list fallback: same drill action as a cell, reachable by Tab. -->
      <details class="mt-1 text-xs">
        <summary class="cursor-pointer text-muted">
          {smallChildren.length} more small folder{smallChildren.length === 1 ? "" : "s"}
        </summary>
        <ul class="mt-1 flex flex-col gap-0.5">
          {#each smallChildren as c (keyOf(c))}
            <li class="flex items-center gap-2">
              {#if canDrill(c)}
                <button
                  type="button"
                  class="min-w-0 truncate text-left text-accent-text hover:underline"
                  title={c.folder || c.name}
                  onclick={() => drill(c)}>{label(c)}</button>
              {:else}
                <span class="min-w-0 truncate" title={c.folder || c.name}>{label(c)}</span>
              {/if}
              <span class="shrink-0 text-muted">
                {fmtBytes(c.total_bytes)} · {c.file_count.toLocaleString()} file{c.file_count === 1 ? "" : "s"}
              </span>
            </li>
          {/each}
        </ul>
      </details>
    {/if}
  {/if}
</div>
