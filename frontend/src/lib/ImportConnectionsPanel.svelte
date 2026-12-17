<script lang="ts">
  import { onMount } from "svelte";
  import {
    createImportConnection, deleteImportConnection, errorMessage, listImportConnections,
    replaceImportKey, updateImportConnection,
    type ImportConnection, type ImportMapping, type Library,
  } from "./api";
  import { COPY_FAILED, copyText } from "./clipboard";
  import { cachedLibraries } from "./configCache";
  import { fmtUtc, relTime } from "./format";
  import { mappingLabel, scanCommand, withMapping } from "./importConnections";
  import { pollResult, usePolling } from "./polling";
  import {
    Alert, Badge, Button, Field, Input, Menu, Modal, Select, StateBlock, Switch, Tabs, confirm, promptText, toast,
  } from "./ui";

  // Sonarr, Radarr, Lidarr or any other tool tells Filearr about a new file, and its
  // folder is scanned within seconds. One connection per app.
  let connections = $state<ImportConnection[]>([]);
  let libraries = $state<Library[]>([]);
  let loaded = $state(false);
  let loadError = $state("");
  let actionError = $state("");
  let adding = $state(false);
  let newName = $state("");
  let busy = $state(false);
  // Shown once: the key just made, with the steps for the app.
  let fresh = $state<{ connection: ImportConnection; key: string } | null>(null);
  // Which instructions the set-up window shows; every connection takes both.
  let kind = $state("arr");
  // The folder list being edited, per connection; absent = as saved.
  let drafts = $state<Record<string, ImportMapping[]>>({});
  let copied = $state("");

  // Agents scan their own libraries; central cannot.
  const scannable = $derived(libraries.filter((l) => !l.source_agent_id));
  const libName = (id: string) => libraries.find((l) => l.id === id)?.name ?? "a deleted library";

  async function load() {
    try {
      connections = await listImportConnections();
      loadError = "";
    } catch (e) {
      loadError = errorMessage(e, { verb: "load the import connections" });
    } finally {
      loaded = true;
    }
  }
  onMount(() => {
    cachedLibraries().then((l) => (libraries = l)).catch(() => {});
    void load();
    // So that the app's Test button visibly arrives.
    const poll = usePolling(() => pollResult(load(), () => loadError), 10_000);
    return () => poll.stop();
  });

  function put(c: ImportConnection) {
    connections = connections.some((x) => x.id === c.id)
      ? connections.map((x) => (x.id === c.id ? c : x))
      : [...connections, c];
  }
  async function act(verb: string, run: () => Promise<void>) {
    actionError = "";
    busy = true;
    try {
      await run();
    } catch (e) {
      actionError = errorMessage(e, { verb });
    } finally {
      busy = false;
    }
  }

  function create(e: SubmitEvent) {
    e.preventDefault();
    void act("add the connection", async () => {
      const { key, ...connection } = await createImportConnection({ name: newName.trim() });
      put(connection);
      fresh = { connection, key };
      adding = false;
      newName = "";
    });
  }
  async function rename(c: ImportConnection) {
    const name = await promptText({ title: "Rename connection", label: "Name", initial: c.name, confirmLabel: "Rename" });
    if (name?.trim()) await act("rename the connection", async () => put(await updateImportConnection(c.id, { name })));
  }
  async function newKey(c: ImportConnection) {
    const ok = await confirm({
      title: `New key for ${c.name}?`,
      message: "The current key stops working at once. You then have to enter the new one in the app.",
      confirmLabel: "Create new key",
    });
    if (!ok) return;
    await act("create a new key", async () => {
      const { key, ...connection } = await replaceImportKey(c.id);
      put(connection);
      fresh = { connection, key };
    });
  }
  async function remove(c: ImportConnection) {
    const ok = await confirm({
      title: `Delete ${c.name}?`,
      message: "Its messages are refused from now on. Remove the webhook in the app as well. Your files and libraries stay as they are.",
      confirmLabel: "Delete",
      tone: "danger",
    });
    if (!ok) return;
    await act("delete the connection", async () => {
      await deleteImportConnection(c.id);
      connections = connections.filter((x) => x.id !== c.id);
    });
  }

  const rows = (c: ImportConnection) => drafts[c.id] ?? c.mappings;
  function edit(c: ImportConnection, next: ImportMapping[]) {
    drafts = { ...drafts, [c.id]: next };
  }
  function save(c: ImportConnection, mappings: ImportMapping[]) {
    return act("save the folders", async () => {
      const waiting = c.unmatched.length;
      const saved = await updateImportConnection(c.id, { mappings });
      put(saved);
      const { [c.id]: _done, ...rest } = drafts;
      drafts = rest;
      const queued = waiting - saved.unmatched.length;
      toast(queued > 0 ? `Folders saved. Scanning ${queued} that waited for this.` : "Folders saved.", { tone: "ok" });
    });
  }
  function setRow(c: ImportConnection, i: number, change: Partial<ImportMapping>) {
    edit(c, rows(c).map((m, k) => (k === i ? { ...m, ...change } : m)));
  }

  const address = (c: ImportConnection) => `${window.location.origin}${c.hook_path}`;
  async function copy(what: string, text: string) {
    if (!(await copyText(text))) return void toast(COPY_FAILED, { tone: "warn" });
    copied = what;
    setTimeout(() => (copied = ""), 1500);
  }
</script>

{#snippet copyLine(label: string, what: string, text: string)}
  <div>
    <div class="text-xs font-medium">{label}</div>
    <div class="mt-1 flex items-center gap-2">
      <code class="min-w-0 grow break-all rounded-control bg-surface-3 px-2 py-1.5 text-sm">{text}</code>
      <Button size="sm" aria-label="Copy {label.toLowerCase()}" onclick={() => copy(what, text)}>{copied === what ? "Copied" : "Copy"}</Button>
    </div>
  </div>
{/snippet}

<section class="mt-8">
  <div class="flex flex-wrap items-center gap-3">
    <p class="max-w-2xl text-sm text-muted">
      Let Sonarr, Radarr, Lidarr or any other tool tell Filearr about a new file. Its folder is
      scanned within seconds, so the file is searchable without waiting for the next scan.
    </p>
    <Button variant="primary" class="sm:ml-auto" onclick={() => (adding = true)}>Add connection…</Button>
  </div>
  {#if actionError && !adding}
    <Alert tone="danger" class="mt-3" onDismiss={() => (actionError = "")}>{actionError}</Alert>
  {/if}

  {#if !loaded || (loadError && connections.length === 0)}
    <StateBlock class="mt-4" state={loadError ? "error" : "loading"} message={loadError || undefined} onRetry={load} compact />
  {:else if connections.length === 0}
    <StateBlock class="mt-4" state="empty" compact message="No connections yet. Add one for each app." />
  {/if}

  <ul class="mt-4 grid gap-4">
    {#each connections as c (c.id)}
      {@const list = rows(c)}
      {@const dirty = drafts[c.id] !== undefined}
      <li class="rounded-panel border border-border p-4">
        <div class="flex flex-wrap items-center gap-3">
          <h3 class="font-semibold">{c.name}</h3>
          {#if !c.enabled}
            <Badge>off</Badge>
          {:else if c.unmatched.length}
            <Badge tone="warn">folder not assigned</Badge>
          {:else if c.last_event_at}
            <Badge tone="ok">connected</Badge>
          {:else}
            <Badge tone="info">waiting for the first message</Badge>
          {/if}
          {#if c.last_event_at}
            <span class="text-sm text-muted" title={fmtUtc(c.last_event_at)}>Last message {relTime(c.last_event_at)}: {c.last_event}</span>
          {/if}
          <span class="grow"></span>
          <Switch
            label="Active"
            disabled={busy}
            bind:checked={() => c.enabled, (enabled) => void act("change the connection", async () => put(await updateImportConnection(c.id, { enabled })))} />
          <Menu
            label="More actions for {c.name}"
            items={[
              { label: "Show address", onSelect: () => (fresh = { connection: c, key: "" }) },
              { label: "Rename…", onSelect: () => void rename(c) },
              { label: "New key…", onSelect: () => void newKey(c) },
              { label: "Delete…", danger: true, onSelect: () => void remove(c) },
            ]} />
        </div>

        {#if c.unmatched.length}
          <Alert tone="warn" class="mt-3" title="{c.name} reported folders that belong to no library">
            <ul class="mt-1 grid gap-2">
              {#each c.unmatched as u (u.path)}
                <li class="flex flex-wrap items-center gap-2">
                  <code class="break-all text-xs">{u.path}</code>
                  {#if u.suggestion}
                    {@const s = u.suggestion}
                    <Button size="sm" disabled={busy} onclick={() => void save(c, withMapping(list, s))}>Use {mappingLabel(s, libName)}</Button>
                  {:else}
                    <Button size="sm" onclick={() => edit(c, withMapping(list, { path: u.path, library_id: "", folder: "" }))}>Assign…</Button>
                  {/if}
                </li>
              {/each}
            </ul>
          </Alert>
        {/if}

        <form
          class="mt-4"
          onsubmit={(e) => { e.preventDefault(); void save(c, list); }}>
          <h4 class="text-sm font-medium">Folders</h4>
          <p class="text-xs text-muted">
            Only needed where the app calls a folder something else than Filearr does: the app's
            <code>/tv</code> may be the folder <code>TV</code> in your library.
          </p>
          <ul class="mt-2 grid gap-3">
            {#each list as m, i (i)}
              <li class="grid items-end gap-2 sm:grid-cols-[1fr_1fr_1fr_auto]">
                <Field label="Folder in the app" required>
                  <Input size="sm" class="font-mono" placeholder="/tv" required value={m.path}
                    oninput={(e) => setRow(c, i, { path: e.currentTarget.value })} />
                </Field>
                <Field label="Library" required>
                  <Select size="sm" required value={m.library_id}
                    onchange={(e) => setRow(c, i, { library_id: e.currentTarget.value })}>
                    <option value="" disabled>Choose…</option>
                    {#each scannable as l (l.id)}<option value={l.id}>{l.name}</option>{/each}
                  </Select>
                </Field>
                <Field label="Folder in the library (blank = top)">
                  <Input size="sm" class="font-mono" placeholder="TV" value={m.folder}
                    oninput={(e) => setRow(c, i, { folder: e.currentTarget.value })} />
                </Field>
                <Button size="sm" variant="ghost" aria-label="Remove folder {m.path || i + 1}"
                  onclick={() => edit(c, list.filter((_, k) => k !== i))}>Remove</Button>
              </li>
            {/each}
          </ul>
          <div class="mt-3 flex flex-wrap gap-2">
            <Button size="sm" onclick={() => edit(c, [...list, { path: "", library_id: "", folder: "" }])}>Add folder</Button>
            {#if dirty}
              <Button size="sm" type="submit" variant="primary" disabled={busy}>Save folders</Button>
              <Button size="sm" variant="ghost" onclick={() => { const { [c.id]: _d, ...rest } = drafts; drafts = rest; }}>Discard</Button>
            {/if}
          </div>
        </form>
      </li>
    {/each}
  </ul>
</section>

<Modal open={adding} onClose={() => { adding = false; actionError = ""; }} title="Add import connection" size="md">
  {#snippet children({ close })}
    <form class="grid gap-3" onsubmit={create}>
      <Field label="Name" hint="The app this is for. Use one connection per app." required>
        <Input bind:value={newName} placeholder="Sonarr" required maxlength={100} />
      </Field>
      {#if actionError}<Alert tone="danger">{actionError}</Alert>{/if}
      <div class="flex justify-end gap-2">
        <Button onclick={close}>Cancel</Button>
        <Button type="submit" variant="primary" disabled={busy || !newName.trim()}>Add</Button>
      </div>
    </form>
  {/snippet}
</Modal>

<Modal open={!!fresh} onClose={() => (fresh = null)} title="Set up {fresh?.connection.name ?? ''}" size="lg">
  {#snippet children({ close })}
    {#if fresh}
      <div class="grid gap-4">
        <Tabs
          bind:value={kind}
          ariaLabel="What reports the files"
          tabs={[{ value: "arr", label: "Sonarr, Radarr, Lidarr" }, { value: "other", label: "Another tool" }]}>
          {#snippet children(active)}
            {#if active === "arr"}
              <ol class="list-decimal space-y-1 pl-5 text-sm">
                <li>In the app, open <strong>Settings → Connect</strong>, add a connection and choose <strong>Webhook</strong>.</li>
                <li>Tick the events for <strong>import</strong>, <strong>upgrade</strong>, <strong>rename</strong> and <strong>delete</strong>.</li>
                <li>Enter the values below. The username can be anything.</li>
                <li>Press <strong>Test</strong>, then save.</li>
              </ol>
            {:else if fresh}
              <p class="mb-3 text-sm">
                Have the tool run this command with the full path of the new file or folder. Tools that
                send JSON can post <code>{'{"path": "/folder/that/changed"}'}</code> to the URL instead.
              </p>
              {@render copyLine("Command", "command", scanCommand(address(fresh.connection), fresh.key || "PASSWORD"))}
            {/if}
          {/snippet}
        </Tabs>
        {@render copyLine("URL", "url", address(fresh.connection))}
        {#if fresh.key}
          {@render copyLine("Password", "key", fresh.key)}
          <Alert tone="warn">Copy the password now. It is not shown again. It can only ask for scans, nothing else.</Alert>
        {:else}
          <p class="text-sm text-muted">
            The password starts with <code>{fresh.connection.key_prefix}</code>. If you no longer have it, create a new key from the menu.
          </p>
        {/if}
        <p class="text-xs text-muted">
          If the app cannot reach this address, use one it can, such as this server's LAN address.
        </p>
        <div class="flex justify-end"><Button variant="primary" onclick={close}>Done</Button></div>
      </div>
    {/if}
  {/snippet}
</Modal>
