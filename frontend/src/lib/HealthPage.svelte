<script lang="ts">
  // What needs attention across the installation: the findings first, worst on
  // top, then one line per check so "nothing listed" can be told from "not looked at".
  import { onDestroy, onMount } from "svelte";
  import { errorMessage, markFindingChecked } from "./api";
  import { fmtClock, fmtDateTime, relTime } from "./format";
  import { attentionList, headline, placeFor, statusLabel } from "./health";
  import { health, loadHealth } from "./health.svelte";
  import { pollResult, usePolling } from "./polling";
  import { Alert, Badge, Button, StateBlock, confirm } from "./ui";

  const POLL_MS = 60_000;

  let error = $state("");
  let loading = $state(false);
  let now = $state(Date.now());
  const report = $derived(health.report);
  const attention = $derived(report ? attentionList(report) : []);

  async function load(refresh = false) {
    loading = true;
    try {
      await loadHealth(refresh);
      error = "";
    } catch (e) {
      error = errorMessage(e);
    } finally {
      loading = false;
      now = Date.now();
    }
  }

  let marking = $state(false);
  async function markChecked(url: string, text: string, contents: boolean) {
    const ok = await confirm({
      title: "Mark as checked?",
      message: contents
        ? `${text}. Their contents as they are now count as correct, and the warning goes away.`
        : `${text}. The warning goes away. It comes back only if another scan finds something unusual.`,
      confirmLabel: "Mark as checked",
    });
    if (!ok) return;
    marking = true;
    try {
      await markFindingChecked(url);
      await load(true);
    } catch (e) {
      error = errorMessage(e, { verb: "mark this as checked" });
    } finally {
      marking = false;
    }
  }

  let poller: { stop(): void } | null = null;
  onMount(() => {
    poller = usePolling(() => pollResult(load(), () => error), POLL_MS, { immediate: true });
  });
  onDestroy(() => poller?.stop());
</script>

<div class="mt-4">
  <div class="flex flex-wrap items-center gap-3">
    <h2 class="text-lg font-semibold">Health</h2>
    {#if report?.checked_at}
      <span class="text-xs text-muted">checked {fmtClock(report.checked_at)}</span>
    {/if}
    <div class="grow"></div>
    <Button size="sm" onclick={() => load(true)} disabled={loading}>{loading ? "Checking…" : "Check now"}</Button>
  </div>

  {#if report}
    {#if error}
      <Alert tone="danger" class="mt-3" onDismiss={() => (error = "")}>{error}</Alert>
    {/if}
    <p class="mt-2 text-sm">{headline(report)}</p>

    {#if attention.length}
      <ul class="mt-4 divide-y divide-border rounded-panel border border-border bg-surface-2">
        {#each attention as f, i (`${f.key}-${i}`)}
          {@const label = statusLabel(f.status)}
          {@const place = placeFor(f.key)}
          <li class="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-start sm:gap-4">
            <div class="shrink-0 sm:w-20"><Badge tone={label.tone}>{label.text}</Badge></div>
            <div class="min-w-0 flex-1">
              <p class="break-words font-medium">
                {f.text}
                {#if f.since}
                  <span class="font-normal text-muted" title={fmtDateTime(f.since)}>({relTime(f.since, now)})</span>
                {/if}
              </p>
              {#if f.detail}<p class="mt-0.5 max-w-prose whitespace-pre-line break-words text-sm text-muted">{f.detail}</p>{/if}
            </div>
            {#if f.checked_url}
              {@const url = f.checked_url}
              <Button size="sm" class="shrink-0 self-start" disabled={marking} aria-label="Mark as checked: {f.text}"
                onclick={() => markChecked(url, f.text, f.key === "damage")}>Mark as checked</Button>
            {/if}
            {#if place}
              <a class="shrink-0 text-sm text-accent-text underline" href={place.href}
                aria-label={`${place.label}: ${f.text}`}>{place.label}</a>
            {/if}
          </li>
        {/each}
      </ul>
    {/if}

    <h3 class="mt-8 font-semibold">All checks</h3>
    <dl class="mt-2 divide-y divide-border border-y border-border text-sm">
      {#each report.checks as c (c.key)}
        {@const label = statusLabel(c.status)}
        <div class="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 py-2 sm:grid-cols-[10rem_1fr_auto]">
          <dt class="font-medium">{c.title}</dt>
          <dd class="col-span-2 row-start-2 break-words text-muted sm:col-span-1 sm:col-start-2 sm:row-start-1">{c.summary}</dd>
          <dd class="col-start-2 row-start-1 sm:col-start-3"><Badge tone={label.tone}>{label.text}</Badge></dd>
        </div>
      {/each}
    </dl>
  {:else if error}
    <StateBlock state="error" message={error} onRetry={() => load()} />
  {:else}
    <StateBlock state="loading" message="Running the checks…" reserve="min-h-svh" />
  {/if}
</div>
