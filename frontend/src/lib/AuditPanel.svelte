<script lang="ts">
  import { fmtClock, fmtDate, fmtUtc } from "./format";
  import { onDestroy, onMount } from "svelte";
  import { latest } from "./latest";
  import { listAudit, listAuditEventTypes, friendlyError, type SecurityEvent } from "./api";
  import { auditQuery, eventTypeOptions, filtersKey, isoOrEmpty, type AuditCursor, type AuditFilters } from "./auditFilters";
  import { Alert, Badge, Button, DataTable, Field, Input, Select, type Tone } from "./ui";

  // P6-T9 security audit feed (admin). Filterable by event type + time range,
  // keyset-paginated (Load more appends the next page).
  // A failed reset (filter change, Apply, first load) replaces the table with
  // a retryable error; a failed "Load more" shows under its button and keeps
  // the rows already loaded.
  let loadError = $state("");
  let moreError = $state("");
  let events = $state<SecurityEvent[]>([]);
  // The cursor is keyed to the APPLIED filters (a snapshot taken on Apply /
  // type change), never to the form inputs: editing Since/Until without
  // pressing Apply cannot mix new filters with an old cursor.
  let nextCursor = $state<AuditCursor | null>(null);
  let applied = $state<AuditFilters>({});
  let loading = $state(false);
  let loadingMore = $state(false);

  let fType = $state("");
  let fSince = $state("");
  let fUntil = $state("");

  // The filter vocabulary is served by the backend; if that fails the select
  // degrades to a free-text box (the feed itself still works).
  let vocab = $state<string[] | null>(null);
  let vocabFailed = $state(false);
  onMount(async () => {
    try {
      vocab = await listAuditEventTypes();
    } catch {
      vocabFailed = true;
    }
  });

  // Last-request-wins: a filter change (load(true)) aborts an older fetch, so a
  // stale page never replaces — or appends to — the newer result.
  const auditLoader = latest((signal, filters: Parameters<typeof listAudit>[0]) =>
    listAudit(filters, signal),
  );
  onDestroy(() => auditLoader.cancel());

  /** reset: snapshot the inputs as the applied filters and start over;
   *  otherwise: the next page of the already-applied filters. */
  async function load(reset: boolean) {
    if (reset) {
      loadError = "";
      applied = { event_type: fType.trim() || undefined, since: isoOrEmpty(fSince), until: isoOrEmpty(fUntil) };
      nextCursor = null;
      events = [];
    }
    moreError = "";
    loading = true;
    loadingMore = !reset;
    const key = filtersKey(applied);
    try {
      const page = await auditLoader.run({ ...auditQuery(applied, nextCursor), limit: 50 });
      if (page === undefined) return;
      events = reset ? page.events : [...events, ...page.events];
      nextCursor = page.next_cursor ? { key, value: page.next_cursor } : null;
      loading = false;
      loadingMore = false;
    } catch (e) {
      if (reset) loadError = friendlyError(e);
      else moreError = friendlyError(e);
      loading = false;
      loadingMore = false;
    }
  }

  onMount(() => load(true));

  // Seconds matter here (event ordering, last activity): local date + HH:mm:ss,
  // with the UTC instant as the tooltip (as LogsPanel).
  function when(ts: string): string {
    const d = fmtDate(ts);
    return d === "—" ? d : `${d} ${fmtClock(ts)}`;
  }
  function eventTone(t: string): Tone {
    if (t === "login_failure" || t === "lockout" || t === "user_deleted") return "danger";
    if (t.endsWith("_login") || t === "login_success" || t === "bootstrap") return "ok";
    return "neutral";
  }
</script>

{#snippet whenCell(e: SecurityEvent)}<span class="whitespace-nowrap tabular-nums text-xs text-muted" title={fmtUtc(e.ts)}>{when(e.ts)}</span>{/snippet}
{#snippet eventCell(e: SecurityEvent)}<Badge tone={eventTone(e.event_type)}>{e.event_type}</Badge>{/snippet}
{#snippet whoCell(e: SecurityEvent)}
  <span class="text-xs">{e.username_attempted ?? (e.principal_id ? e.principal_id.slice(0, 8) : "—")}</span>
{/snippet}
{#snippet ipCell(e: SecurityEvent)}<span class="font-mono text-xs text-muted">{e.ip ?? "—"}</span>{/snippet}
{#snippet detailsCell(e: SecurityEvent)}
  <!-- JSON has no spaces to wrap at: break anywhere so one long token never
       widens the table (P10 fix wave, I2). -->
  <span class="text-xs text-muted [overflow-wrap:anywhere]">{e.details ? JSON.stringify(e.details) : ""}</span>
{/snippet}

<section class="mt-8">
  <h3 class="text-lg font-semibold">Security audit</h3>
  <p class="text-xs text-muted">
    Login/logout, account lifecycle, permission changes and lockouts.
  </p>

  <div class="mt-3 flex flex-wrap items-end gap-2">
    <!-- Fixed width (CLS): the Select would otherwise widen when the event
         vocabulary lands and re-wrap the filter row over the table. -->
    <Field label="Event type" class="w-56">
      {#if vocabFailed}
        <Input bind:value={fType} placeholder="e.g. login_failure (blank = all)" />
      {:else}
        <Select bind:value={fType} onchange={() => load(true)} disabled={vocab === null}>
          <option value="">all</option>
          {#each eventTypeOptions(vocab ?? [], fType) as t (t)}
            <option value={t}>{t}</option>
          {/each}
        </Select>
      {/if}
    </Field>
    <Field label="Since"><Input type="datetime-local" bind:value={fSince} /></Field>
    <Field label="Until"><Input type="datetime-local" bind:value={fUntil} /></Field>
    <Button onclick={() => load(true)}>Apply</Button>
  </div>

  <DataTable
    class="mt-3"
    caption="Security events"
    captionHidden
    stackBelow="lg"
    columns={[
      { key: "ts", label: "When", cell: whenCell },
      { key: "event_type", label: "Event", cell: eventCell },
      { key: "username_attempted", label: "Who", cell: whoCell },
      { key: "ip", label: "IP", cell: ipCell },
      { key: "details", label: "Details", cell: detailsCell },
    ]}
    rows={events}
    rowKey={(e) => e.id}
    loading={loading && !loadingMore}
    error={loadError || null}
    onRetry={() => load(true)}
    emptyMessage="No events match these filters. Widen the time range or pick all event types."
  />

  {#if nextCursor}
    <Button class="mt-3" disabled={loading} onclick={() => load(false)}>
      {loading ? "Loading…" : "Load more"}
    </Button>
  {/if}
  {#if moreError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (moreError = "")}>{moreError}</Alert>
  {/if}
</section>
