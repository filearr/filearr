<script lang="ts">
  import { cachedLibraries } from "./configCache";
  import { fmtBytes, fmtDateTime, relTime } from "./format";
  import { onDestroy, onMount } from "svelte";
  import { latest } from "./latest";
  import { reportQuery } from "./reportQuery";
  import CustomReportsPage from "./CustomReportsPage.svelte";
  import ExportsPanel from "./ExportsPanel.svelte";
  import ReportSchedulesPanel from "./ReportSchedulesPanel.svelte";
  import ItemDetail from "./ItemDetail.svelte";
  import FolderTreemap from "./FolderTreemap.svelte";
  import { encodeSearchHash } from "./searchparams";
  import { gotoBrowse } from "./routes";
  import {
    listReports,
    runReport,
    keepReportRow,
    canWrite,
    downloadReport,
    enqueueReportExport,
    EXPORT_FORMATS,
    type ExportFormat,
    type ReportMeta,
    type ReportPage,
    type ReportRunOpts,
    type RowKeep,
    type Library,
    errorStatus,
    errorMessage,
  } from "./api";
  import { Alert, Button, Checkbox, DataTable, Field, Input, Popover, Select, StateBlock } from "./ui";
  import type { AuthPrincipal } from "./api";

  // Who is signed in: the schedules panel hides what this role cannot do.
  let { me = null, authDisabled = false }: { me?: AuthPrincipal | null; authDisabled?: boolean } = $props();

  // ------------------------------------------------------------------ //
  // P11 reporting v1 + polish — pick a canned report, run it (paginated  //
  // table), optionally filter by library, and export the full result as  //
  // CSV / NDJSON / XML. Rows are interactive per the report's row_link:   //
  // per-item rows open the ItemDetail modal (like a search hit); an       //
  // aggregate extension/hash row deep-links into a pre-filtered search.   //
  // ------------------------------------------------------------------ //

  const uid = $props.id();
  let reports = $state<ReportMeta[]>([]);
  let libs = $state<Library[]>([]);
  let selected = $state<ReportMeta | null>(null);
  let library = $state("");
  let page = $state<ReportPage | null>(null);
  let offset = $state(0);
  // `listError`: the report registry load (in place of the list); `error`: a
  // run (in place of the result table); `dlError`: a download/queue failure,
  // under the Download menu.
  let listError = $state("");
  let error = $state("");
  let dlError = $state("");
  let loading = $state(false);
  let downloading = $state(false);
  // The in-flight streaming download (B40): Cancel aborts it, and so does
  // leaving the page.
  let downloadCtl: AbortController | null = null;
  let downloadOpen = $state(false);
  let showAllColumns = $state(false);
  let detailId = $state<string | null>(null); // open ItemDetail id
  let queued = $state(""); // background-export queued notice
  let exportsPanel = $state<ReturnType<typeof ExportsPanel>>();

  // IN-T3: `largest_folders` gains a treemap MODE. Deliberately a mode of this
  // page, not a separate page or a forked component tree — the report selector,
  // library filter and export dropdown all still apply, and the canned report
  // (and every export of it) is completely unchanged. The treemap drives its own
  // hierarchical endpoint because the flat top-N report cannot express nesting.
  const TREEMAP_REPORT = "largest_folders";
  let viewMode = $state<"table" | "treemap">("table");
  const treemapAvailable = $derived(selected?.id === TREEMAP_REPORT);
  const showTreemap = $derived(treemapAvailable && viewMode === "treemap");

  // IN-T2: one generic numeric parameter, rendered ONLY for reports whose meta
  // declares `supports_threshold`. No per-report special-casing here — a future
  // report that declares it gets the input for free.
  let thresholdDays = $state(0);

  const pageSize = $derived(selected ? selected.default_limit : 100);
  // The on-screen filter, as reportQuery reads it (B2): it decides per report
  // whether library/threshold apply and whether an export carries a limit.
  const filter = $derived({ libraryId: library, thresholdDays });

  // Bytes-ish columns get human formatting; everything else prints as text.
  const BYTE_COLUMNS = new Set(["size", "total_bytes", "wasted_bytes", "size_without_copy"]);
  // Wide path-context columns: present in every export, hidden in the table by
  // default behind a toggle (keep the table readable — library + rel_path).
  const WIDE_COLUMNS = new Set(["path", "native_path", "share_url"]);

  const visibleColumns = $derived(
    page
      ? page.columns.filter((c) => showAllColumns || !WIDE_COLUMNS.has(c))
      : [],
  );
  const hasWideColumns = $derived(
    !!page && page.columns.some((c) => WIDE_COLUMNS.has(c)),
  );

  function cell(row: Record<string, unknown>, col: string): string {
    const v = row[col];
    if (v == null) return "";
    if (BYTE_COLUMNS.has(col) && typeof v === "number") return fmtBytes(v, { zero: "0" });
    return typeof v === "object" ? JSON.stringify(v) : String(v);
  }

  // The interactive affordance for a row, driven by the report's row_link.
  function rowActionLabel(): string | null {
    if (!selected) return null;
    switch (selected.row_link) {
      case "item":
        return "Open";
      case "search_ext":
        return "Find files";
      case "search_hash":
        return "Find copies";
      case "browse":
        return "Browse";
      default:
        return null;
    }
  }

  function rowActionDisabled(row: Record<string, unknown>): boolean {
    if (!selected) return true;
    if (selected.row_link === "item") return !row.item_id;
    if (selected.row_link === "search_ext") return !row.extension;
    if (selected.row_link === "search_hash")
      return !(row.content_hash || row.quick_hash);
    if (selected.row_link === "browse") return !(row.library_id && row.folder);
    return true;
  }

  function activateRow(row: Record<string, unknown>) {
    if (!selected) return;
    if (selected.row_link === "item") {
      if (row.item_id) detailId = String(row.item_id);
    } else if (selected.row_link === "search_ext") {
      const ext = String(row.extension ?? "");
      if (ext) location.hash = encodeSearchHash({ extension: ext });
    } else if (selected.row_link === "search_hash") {
      const h = String(row.content_hash ?? row.quick_hash ?? "");
      if (h) location.hash = encodeSearchHash({ hash: h });
    } else if (selected.row_link === "browse") {
      if (row.library_id && row.folder)
        gotoBrowse(String(row.library_id), row.folder === "/" ? "" : String(row.folder));
    }
  }

  async function select(r: ReportMeta) {
    selected = r;
    offset = 0;
    showAllColumns = false;
    showKept = false;
    keepError = "";
    // Every report starts in the table: the treemap is an opt-in lens, and
    // landing in it would hide the columns the report actually documents.
    viewMode = "table";
    // Seed the threshold from the report's own declared default (730 days for
    // `stale_files`) so the first run matches what the description promises.
    thresholdDays = r.default_threshold_days ?? 0;
    if (!r.supports_library) library = "";
    // Another report's rows (and columns) must not linger dimmed while this
    // one runs; paging the same report keeps its rows on screen.
    page = null;
    // The previous report's download failure / queued notice belongs to it.
    dlError = "";
    queued = "";
    await load();
  }

  // Last-request-wins: switching report or paging aborts the older run, and a
  // superseded run leaves `loading` to the newer one.
  const reportLoader = latest((signal, id: string, opts: ReportRunOpts) =>
    runReport(id, opts, signal),
  );
  onDestroy(() => reportLoader.cancel());

  // Rows somebody chose to keep are left out unless asked for.
  let showKept = $state(false);
  let keepError = $state("");
  const mayKeep = $derived(!!page?.can_keep && (authDisabled || canWrite(me)));

  async function setKept(row: Record<string, unknown>, kept: boolean) {
    if (!selected) return;
    keepError = "";
    try {
      await keepReportRow(selected.id, row.keep as RowKeep, kept);
      // The last row of a page went: step back to one that has rows.
      if (kept && !showKept && page?.count === 1 && offset > 0) offset = Math.max(0, offset - pageSize);
      await load();
    } catch (e) {
      keepError = errorMessage(e, { verb: "change this" });
    }
  }

  async function load(fresh = false) {
    if (!selected) return;
    error = "";
    loading = true;
    try {
      const r = await reportLoader.run(
        selected.id,
        { ...reportQuery(selected, { mode: "page", offset, ...filter }), fresh, showKept },
      );
      if (r === undefined) return;
      page = r;
      loading = false;
    } catch (e) {
      error = errorMessage(e);
      page = null;
      loading = false;
    }
  }

  async function nextPage() {
    if (!page?.has_more) return;
    offset += pageSize;
    await load();
  }
  async function prevPage() {
    if (offset <= 0) return;
    offset = Math.max(0, offset - pageSize);
    await load();
  }

  async function download(format: ExportFormat) {
    if (!selected || downloading) return;
    downloadOpen = false;
    dlError = "";
    downloading = true;
    const ctl = new AbortController();
    downloadCtl = ctl;
    try {
      await downloadReport(selected, format, filter, ctl.signal);
    } catch (e) {
      // A cancel is the user's own doing: nothing to report.
      if (!ctl.signal.aborted) dlError = errorMessage(e, { verb: "download this report" });
    } finally {
      if (downloadCtl === ctl) {
        downloadCtl = null;
        downloading = false;
      }
    }
  }

  function cancelDownload() {
    downloadCtl?.abort();
    downloadCtl = null;
    downloading = false;
  }
  onDestroy(() => downloadCtl?.abort());

  async function queueBackground(format: ExportFormat) {
    if (!selected) return;
    downloadOpen = false;
    queued = "";
    dlError = "";
    try {
      await enqueueReportExport(selected.id, format, reportQuery(selected, { mode: "export", ...filter }));
      queued = `Queued a background ${format.toUpperCase()} export — it is listed in the Exports panel below.`;
      void exportsPanel?.refresh();
    } catch (e) {
      dlError = errorMessage(e, { verb: "export this report" });
    }
  }

  // B40: the report list and the library list load independently, so a 403 on
  // libraries (a scoped key) leaves the reports usable with "All libraries".
  let libsError = $state("");
  // The registry settled (loaded or failed). Everything below the list waits
  // for it: a live registry is thousands of px tall, so anything rendered
  // under it first would be shoved off-screen when it lands (CLS). Once it has
  // landed those panels mount below the fold, where nothing visible moves.
  // The registry's order, under the headings in the order they first appear.
  const groups = $derived.by(() => {
    const by = new Map<string, ReportMeta[]>();
    for (const r of reports) by.set(r.group, [...(by.get(r.group) ?? []), r]);
    return [...by];
  });
  // "Permissions: changes (drift)" reads "Changes (drift)" under that heading.
  function titleIn(group: string, title: string): string {
    if (!title.startsWith(`${group}: `)) return title;
    const rest = title.slice(group.length + 2);
    return rest.charAt(0).toUpperCase() + rest.slice(1);
  }

  let listSettled = $state(false);
  async function loadRegistry() {
    listError = "";
    try {
      reports = await listReports();
    } catch (e) {
      listError = errorMessage(e);
    } finally {
      listSettled = true;
    }
  }
  async function loadLibraries() {
    libsError = "";
    try {
      libs = await cachedLibraries();
    } catch (e) {
      libs = [];
      libsError = errorStatus(e) === 403
        ? "You can't list libraries, so only All libraries is offered."
        : `Library list unavailable: ${errorMessage(e)}`;
    }
  }
  onMount(() => {
    void loadRegistry();
    void loadLibraries();
  });

  // DataTable columns for the current page: one per visible report column,
  // plus the row_link action when the report has one.
  const tableColumns = $derived([
    ...visibleColumns.map((c) => ({
      key: c,
      label: c,
      align: (BYTE_COLUMNS.has(c) ? "right" : "left") as "left" | "right",
    })),
    ...(rowActionLabel() || mayKeep ? [{ key: "__action", label: "Actions", align: "right" as const, cell: actionCell }] : []),
  ]);
  // B40: rows keyed by `item_id` when the page has one per row (item reports);
  // aggregate rows carry no id, so they fall back to their index in the page.
  const rowKeys = $derived.by(() => {
    const rows = page?.rows ?? [];
    const ids = rows.map((r) => (r.item_id == null ? null : String(r.item_id)));
    const unique = ids.every((x) => x !== null) && new Set(ids).size === ids.length;
    return new Map(rows.map((r, i) => [r, unique ? `item:${ids[i]}` : `row:${i}`]));
  });
  const rowKey = (row: Record<string, unknown>) => rowKeys.get(row) ?? "";
</script>

{#snippet actionCell(row: Record<string, unknown>)}
  <div class="flex justify-end gap-1">
    {#if mayKeep}
      {@const kept = (row.keep as RowKeep).kept}
      <Button
        size="sm"
        variant="ghost"
        title={kept ? "Show this row again" : "This is fine as it is: leave it out of this report until something about it changes"}
        onclick={() => setKept(row, !kept)}>{kept ? "Stop keeping" : "Keep"}</Button>
    {/if}
    {#if rowActionLabel()}
      <Button size="sm" onclick={() => activateRow(row)} disabled={rowActionDisabled(row)}>
        {rowActionLabel()}
      </Button>
    {/if}
  </div>
{/snippet}

<div class="grid grid-cols-1 gap-6 lg:grid-cols-[20rem_1fr]">
  <!-- registry list: name and one line each; the full description shows with the
       selected report -->
  <aside class="space-y-2">
    <h2 class="text-lg font-semibold">Reports</h2>
    {#if listError}
      <StateBlock state="error" message={listError} onRetry={loadRegistry} compact />
    {:else if reports.length === 0}
      <!-- reserve: about two report tiles, so the panels below stay put. -->
      <StateBlock state="loading" message="Loading reports…" compact reserve="min-h-38" />
    {/if}
    {#each groups as [group, entries], i (group)}
      <section aria-labelledby="{uid}-group-{i}">
        <h3 id="{uid}-group-{i}" class="mt-4 mb-1 text-sm font-semibold text-muted">{group}</h3>
        <ul class="divide-y divide-border overflow-hidden rounded-control border border-border">
          {#each entries as r (r.id)}
            <li>
              <button
                type="button"
                class="w-full px-3 py-2 text-left text-sm {selected?.id === r.id ? 'bg-accent/10' : 'hover:bg-surface-3'}"
                aria-pressed={selected?.id === r.id}
                onclick={() => select(r)}>
                <span class="block font-medium {selected?.id === r.id ? 'text-accent-text' : ''}">{titleIn(group, r.title)}</span>
                <span class="mt-0.5 block text-xs text-muted">{r.summary}</span>
              </button>
            </li>
          {/each}
        </ul>
      </section>
    {/each}
  </aside>

  <!-- result panel (after the registry settles: on a phone it sits under the
       list, see listSettled) -->
  {#if listSettled}
  <section class="min-w-0">
    {#if !selected}
      <StateBlock state="empty" message="Select a report to run it." />
    {:else}
      <div class="mb-3 flex flex-wrap items-end gap-3">
        <h3 class="text-base font-semibold">{selected.title}</h3>
        {#if selected.supports_library}
          <!-- Kit controls fill their parent: sizing wrapper. -->
          <div>
            <Select
              size="sm"
              aria-label="Filter by library"
              bind:value={library}
              onchange={() => { offset = 0; load(); }}>
              <option value="">All libraries</option>
              {#each libs as l (l.id)}
                <option value={l.id}>{l.name}</option>
              {/each}
            </Select>
            {#if libsError}<p class="mt-1 text-xs text-muted">{libsError}</p>{/if}
          </div>
        {/if}
        {#if selected.supports_threshold}
          <!-- IN-T2 threshold. Rendered off the report's own metadata, with the
               report's own label ("Not modified in the last N days") — the page
               knows nothing about which report this is. -->
          <Field label={selected.threshold_label || "Threshold (days)"}>
            <div class="w-24">
              <Input
                type="number"
                size="sm"
                min="1"
                max="36500"
                step="1"
                bind:value={thresholdDays}
                onchange={() => { offset = 0; load(); }} />
            </div>
          </Field>
        {/if}
        {#if hasWideColumns && !showTreemap}
          <Checkbox size="sm" label="Show path columns" bind:checked={showAllColumns} />
        {/if}
        {#if treemapAvailable}
          <!-- IN-T3 table/treemap toggle. Same chip-group convention as the
               Search page's list/grid/map switch (segment chrome, not Buttons). -->
          <div
            class="flex items-center overflow-hidden rounded-control border border-border-strong"
            role="group"
            aria-label="Folder view">
            <button
              type="button"
              class="px-3 py-1 text-sm {viewMode === 'table' ? 'bg-accent text-accent-fg' : ''}"
              aria-pressed={viewMode === "table"}
              title="The canned report: a flat top-N of the largest folders across every depth"
              onclick={() => (viewMode = "table")}>Table</button>
            <button
              type="button"
              class="px-3 py-1 text-sm {viewMode === 'treemap' ? 'bg-accent text-accent-fg' : ''}"
              aria-pressed={viewMode === "treemap"}
              title="A drill-down map: one level at a time, cell area proportional to folder size"
              onclick={() => (viewMode = "treemap")}>Treemap</button>
          </div>
        {/if}
        <div class="grow"></div>
        <!-- Download menu: CSV / NDJSON / XML streaming exports, plus the same
             formats queued as background exports. -->
        {#if downloading}
          <Button size="sm" onclick={cancelDownload}>Cancel download</Button>
        {/if}
        <Popover bind:open={downloadOpen} ariaLabel="Download" align="end" class="w-40 p-1">
          {#snippet trigger({ props })}
            <Button size="sm" {...props} disabled={downloading}>
              {downloading ? "Preparing…" : "Download"}<span aria-hidden="true"> ▾</span>
            </Button>
          {/snippet}
          {#each EXPORT_FORMATS as f (f)}
            <button
              type="button"
              class="block w-full rounded-control px-3 py-1.5 text-left text-sm hover:bg-surface-3"
              onclick={() => download(f)}>
              {f.toUpperCase()}
            </button>
          {/each}
          <div class="my-1 border-t border-border"></div>
          {#each EXPORT_FORMATS as f (f)}
            <button
              type="button"
              class="block w-full rounded-control px-3 py-1.5 text-left text-xs text-muted hover:bg-surface-3 hover:text-fg"
              onclick={() => queueBackground(f)}>
              Background {f.toUpperCase()}
            </button>
          {/each}
        </Popover>
      </div>
      {#key selected.id}
        <p class="text-sm text-muted">{selected.summary}</p>
        <details class="mb-3 mt-1 max-w-3xl text-sm">
          <summary class="cursor-pointer text-accent-text">About this report</summary>
          <p class="mt-1 text-muted">{selected.description}</p>
        </details>
      {/key}
      {#if dlError}
        <Alert tone="danger" class="mb-3" onDismiss={() => (dlError = "")}>{dlError}</Alert>
      {/if}
      {#if queued}
        <Alert tone="ok" class="mb-3" onDismiss={() => (queued = "")}>{queued}</Alert>
      {/if}

      {#if selected.id === "duplicate_files" || selected.id === "duplicate_files_detail"}
        <!-- The same amber caveat covers the per-COPY report (IN-T1): hash_tier
             rides every row there, and an operator about to feed the export to a
             delete script needs the sampled-vs-verified distinction in front of
             them, not only in the docs. Standing caveat: no live role. -->
        <Alert tone="warn" class="mb-3" live={false}>
          <p class="text-xs">
            A <code>quick_hash</code> tier is a <strong>sampled signal, not
            byte-verified</strong> — groups keyed on a partial (head+tail) hash may
            include files that merely share those windows. A <code>content_hash</code>
            tier is a full-hash-confirmed exact duplicate. Zero-byte files are
            excluded.
            {#if selected.id === "duplicate_files_detail"}
              <strong>keep_hint</strong> is DATA, not a decision: rank 0 is simply the
              newest copy in its group. Filearr never touches your files — export the
              rows and let your own script act.
            {/if}
          </p>
        </Alert>
      {/if}

      {#if showTreemap}
        <!-- Treemap mode replaces the table only; the report selector, library
             filter and exports above stay exactly as they were. -->
        <FolderTreemap libraryId={selected.supports_library ? library : ""} />
      {:else}
        {#if keepError}
          <Alert tone="danger" class="mb-3" onDismiss={() => (keepError = "")}>{keepError}</Alert>
        {/if}
        {#if page && (page.computed_at || page.kept > 0)}
          <div class="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted">
            {#if page.computed_at}
              <span title={fmtDateTime(page.computed_at)}>Worked out {relTime(page.computed_at)}.</span>
              <Button size="sm" disabled={loading} onclick={() => { offset = 0; void load(true); }}>Work it out again</Button>
            {/if}
            {#if page.kept > 0}
              <Checkbox
                size="sm"
                label={`Show ${page.kept.toLocaleString()} kept ${page.kept === 1 ? "row" : "rows"}`}
                bind:checked={() => showKept, (v) => { showKept = v; offset = 0; void load(); }} />
            {/if}
          </div>
        {/if}
        <DataTable
          caption="{selected.title} results"
          captionHidden
          columns={tableColumns}
          rows={page?.rows ?? []}
          {rowKey}
          accessor={(row, k) => cell(row, k)}
          {loading}
          error={error || null}
          onRetry={() => load()}
          emptyMessage="No rows. Change the library filter or threshold, or pick another report." />

        {#if page}
          <div class="mt-3 flex items-center gap-3 text-sm">
            <Button size="sm" onclick={prevPage} disabled={offset <= 0 || loading}>Previous</Button>
            <span class="text-muted">
              rows {page.count === 0 ? 0 : offset + 1}–{offset + page.count}
            </span>
            <Button size="sm" onclick={nextPage} disabled={!page.has_more || loading}>Next</Button>
          </div>
        {/if}
      {/if}
    {/if}
  </section>
  {/if}
</div>

{#if detailId}
  <ItemDetail id={detailId} onClose={() => (detailId = null)} onOpen={(nid) => (detailId = nid)} />
{/if}

{#if listSettled}
  <CustomReportsPage onExportQueued={() => void exportsPanel?.refresh()} />

  <ReportSchedulesPanel
    current={selected ? { meta: selected, ...filter } : null}
    libraries={libs}
    {me}
    {authDisabled} />

  <ExportsPanel bind:this={exportsPanel} {reports} />
{/if}
