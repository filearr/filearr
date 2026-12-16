<script lang="ts">
  import { fmtDateTime } from "../format";
  import { actionGate, certWarning, commandRow, lastSeenText, onlineState, rejectedUpdate, type CommandRow } from "../agentsFleet";
  import {
    Alert,
    Badge,
    Button,
    Checkbox,
    DataTable,
    Field,
    Input,
    ScrollRegion,
    StateBlock,
    toneForStatus,
    type Tone,
  } from "../ui";
  import {
    CAPABILITY_TOOLS,
    POLICY_FIELDS,
    POLICY_SECTIONS,
    ignoredPolicySettings,
    type AgentCapabilities,
  } from "../agentPolicyDoc";
  import { provenanceFor } from "../configGroups";
  import { toolChip } from "../hostTools";
  import {
    agentToolCell,
    buildRows,
    modulesSummary,
    orUnknown,
    rehashCell,
    toolPathCell,
    type AgentAboutModule,
    type AgentAboutTool,
  } from "../agentAbout";
  import type { AgentOut, EffectiveConfigOut } from "../api";
  import { AGENTS_PAGE, agentsContext } from "./AgentsController.svelte";

  // Agents → Fleet (P9 4b): the fleet count tiles and the registered-agents
  // table with its expanded detail row (capabilities, health, membership,
  // effective configuration, re-hash band, command history, About). Moved
  // verbatim from the page; state and actions live in the page's
  // AgentsController.
  const c = agentsContext.get();

  // Compact tooltip from the agent's self-reported health snapshot (rides its
  // command poll; stored verbatim on the agent row). Before an agent's first
  // report there is none — the tooltip degrades to the last-seen timestamp alone.
  function healthTitle(a: AgentOut): string {
    const lines: string[] = [
      a.last_seen_at ? `last seen ${fmtDateTime(a.last_seen_at)}` : "never seen",
    ];
    const h = a.health;
    if (h) {
      if (typeof h.uptime_s === "number") {
        const s = h.uptime_s;
        const up = s >= 86400 ? `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`
          : s >= 3600 ? `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
          : `${Math.floor(s / 60)}m`;
        lines.push(`uptime ${up}`);
      }
      if (typeof h.outbox_pending === "number") lines.push(`replication backlog ${h.outbox_pending} event${h.outbox_pending === 1 ? "" : "s"}`);
      if (typeof h.index_items === "number") lines.push(`local index ${h.index_items.toLocaleString()} items`);
      if (typeof h.cert_not_after === "string") lines.push(`certificate valid until ${fmtDateTime(h.cert_not_after)}`);
      const scan = h.scan as Record<string, unknown> | undefined;
      if (scan && typeof scan.status === "string") {
        lines.push(`scan: ${scan.status}${typeof scan.seen === "number" ? ` (${scan.seen} seen)` : ""}`);
      }
      // Parity phase 3: the last re-extraction sweep. This tooltip is a FIXED
      // key list, so an agent-reported key that is not named here is collected
      // and stored and then never seen by anyone — the reason to render it is
      // that "has the backfill finished on this box" is otherwise only
      // answerable from the command history.
      const rx = h.reextract as Record<string, unknown> | undefined;
      if (rx && typeof rx.started === "string") {
        const enriched =
          typeof rx.extracted === "number" && typeof rx.seen === "number"
            ? ` (${rx.extracted.toLocaleString()} enriched of ${rx.seen.toLocaleString()} seen)`
            : "";
        const when =
          rx.complete && typeof rx.finished === "string"
            ? `completed ${fmtDateTime(rx.finished)}`
            : `in progress since ${fmtDateTime(rx.started)}`;
        lines.push(`re-extract: ${when}${enriched}`);
      }
      // QH-T6: the quick_hash migration. Same fixed-key-list caveat as the block
      // above — and this one has nowhere else to be seen at a glance, since
      // central cannot derive an agent's hash provenance from the catalogue.
      const rh = h.rehash as Record<string, unknown> | undefined;
      if (rh && typeof rh.started === "string") {
        // changed/verified stay apart: "0 corrected, 40,000 already correct" is
        // a converged agent, and summing them hides exactly that.
        const counts =
          typeof rh.changed === "number" && typeof rh.verified === "number"
            ? ` (${rh.changed.toLocaleString()} corrected, ${rh.verified.toLocaleString()} already correct)`
            : "";
        const when =
          rh.complete && typeof rh.finished === "string"
            ? `completed ${fmtDateTime(rh.finished)}`
            : `in progress since ${fmtDateTime(rh.started)}`;
        lines.push(`hash migration: ${when}${counts}`);
      }
      // 2026-08-10 local scan controls. Same reason as the re-extract block
      // above: this tooltip is a FIXED key list, so an agent-reported key that
      // is not named here is collected, stored, and then never seen by anyone.
      // Both of these change what the agent is DOING, so both have to surface:
      // an agent paused by its local operator looks identical to a healthy idle
      // one from central, and a locally-edited schedule means this agent's
      // group policy is not the whole story for it.
      if (h.local_scan_paused === true) lines.push("scanning paused locally (on the agent)");
      const lo = h.local_overrides as Record<string, unknown> | undefined;
      if (lo) {
        const bits: string[] = [];
        if (typeof lo.scan_cron === "string") bits.push(`cron ${lo.scan_cron}`);
        if (typeof lo.scan_interval_seconds === "number")
          bits.push(`every ${lo.scan_interval_seconds}s`);
        if (typeof lo.scan_on_start === "boolean")
          bits.push(`on start ${lo.scan_on_start ? "yes" : "no"}`);
        if (typeof lo.roots_edited_at === "string")
          bits.push(`roots edited ${fmtDateTime(lo.roots_edited_at)}`);
        if (bits.length) lines.push(`local overrides: ${bits.join(", ")}`);
      }
      // 2026-08-10 share mappings. Same fixed-key-list caveat as above. Central
      // renders network-open links from the hints these mappings produce, so a
      // fleet where nothing is mapped, or where an entry was skipped as
      // malformed, is invisible here without this line — the agent only ever
      // logs the skip.
      const sm = h.share_map as Record<string, unknown> | undefined;
      if (sm && typeof sm.roots === "number") {
        const mapped = typeof sm.mapped === "number" ? sm.mapped : 0;
        const rejected = typeof sm.rejected === "number" ? sm.rejected : 0;
        let line = `share map: ${mapped}/${sm.roots} scan root${sm.roots === 1 ? "" : "s"} resolve to a network location`;
        if (rejected > 0)
          line += `, ${rejected} malformed entr${rejected === 1 ? "y" : "ies"} skipped (fix them on the agent)`;
        lines.push(line);
      }
      if (a.health_at) lines.push(`health as of ${fmtDateTime(a.health_at)}`);
    }
    return lines.join("\n");
  }

  // The health snapshot is an opaque blob, so narrow the share-map counts once
  // here rather than at each use — the badge and the tooltip must agree on what
  // counts as an error.
  function shareMapRejects(a: AgentOut): number {
    const sm = a.health?.share_map as Record<string, unknown> | undefined;
    return sm && typeof sm.rejected === "number" ? sm.rejected : 0;
  }

  /** Online-cell badge: the server's flag; offline only stands out for an
   *  active agent (a pending or revoked one is expected to be offline). */
  const ONLINE_TONE = {
    online: toneForStatus("online"),
    offline: toneForStatus("offline"),
    idle: "neutral",
  } satisfies Record<string, Tone>;
  const EXTRACTION_FIELDS = POLICY_FIELDS.filter((f) => f.section === "extraction");
  const capsOf = (a: AgentOut): AgentCapabilities | null =>
    (a.capabilities as AgentCapabilities | null) ?? null;
  const TOOL_CHIP_TONE: Record<"ok" | "warn" | "muted", Tone> = {
    ok: "ok",
    // Amber is reserved for `outdated`, and matches the "this agent will ignore"
    // chips below: both mean "working, but not doing what you think".
    warn: "warn",
    muted: "neutral",
  };
  /** Tone → classes for the About panel's cells. Same vocabulary the About page
   *  uses; `warn` stays reserved for a tool below its minimum so amber keeps
   *  meaning "act on this", and `bad` appears only for the path rule violation
   *  that must never happen. */
  const ABOUT_TONE_CLASS: Record<"ok" | "bad" | "warn" | "muted", string> = {
    ok: "text-fg",
    bad: "text-danger",
    warn: "text-warn",
    muted: "text-muted",
  };

  function fmtPolicyValue(v: unknown): string {
    if (v === undefined) return "not set";
    if (Array.isArray(v) || (v && typeof v === "object")) return JSON.stringify(v);
    return String(v);
  }

  /** The merged POLICY half of the delivered document: every top-level key except
   *  `group`, which is the settings section the composer folds in. Rendering the
   *  whole blob would show that nested object as one unreadable line. */
  function policyOf(eff: EffectiveConfigOut): Record<string, unknown> {
    const { group: _group, ...policy } = eff.document;
    return policy;
  }

  const settingsOf = (eff: EffectiveConfigOut): Record<string, unknown> =>
    (eff.document.group as Record<string, unknown> | undefined) ?? {};

  /** Keys in the merged policy that no POLICY_FIELDS entry renders — forward-compat
   *  keys from a newer agent build. Listed rather than hidden: they are part of
   *  what this agent receives, and silence would read as "not set". */
  function extraPolicyKeys(eff: EffectiveConfigOut): string[] {
    const known = new Set(POLICY_FIELDS.map((f) => f.key));
    return Object.keys(policyOf(eff))
      .filter((k) => !known.has(k))
      .sort();
  }
</script>

<!-- Honesty chip: the setting is validated, stored and delivered over the config
     channel, but no shipped agent build acts on it yet. Better to say so here
     than to let an operator conclude the fleet is misbehaving. -->
{#snippet notEnforced(why: string)}
  <span title={why}><Badge tone="warn">not enforced yet</Badge></span>
{/snippet}

<!-- ---- registered-agents table cells ---------------------------------------
     DataTable renders each cell twice (table ≥md, card list <md), so nothing
     here carries an id, a bind:this or focus management. -->
{#snippet agentNameCell(a: AgentOut)}
  <span class="font-medium">{a.name}</span>
{/snippet}

{#snippet agentHostCell(a: AgentOut)}
  <span class="font-mono text-xs text-muted">{a.hostname}</span>
{/snippet}

{#snippet agentPlatformCell(a: AgentOut)}
  <span class="text-muted">{a.platform}</span>
{/snippet}

{#snippet agentStatusCell(a: AgentOut)}
  <Badge tone={toneForStatus(a.status)}>{a.status}</Badge>
{/snippet}

{#snippet agentOnlineCell(a: AgentOut)}
  {@const online = onlineState(a)}
  {@const cert = a.status === "active" ? certWarning(a.health, online === "online", c.now) : null}
  {@const rej = rejectedUpdate(a.health)}
  <div class="flex flex-wrap items-center gap-1" title={healthTitle(a)}>
    <!-- Offline only matters for an active agent; a pending or revoked one is
         expected to be offline, and its Status badge already says why. -->
    <Badge tone={ONLINE_TONE[online]}>{online === "online" ? "online" : "offline"}</Badge>
    <span
      class="text-xs tabular-nums text-muted"
      title="Last heartbeat: every authenticated request from the agent (command poll ~60s, update poll, replication) refreshes it.">{lastSeenText(a.last_seen_at, c.now)}</span>
    {#if cert}
      <span title={cert.title}><Badge tone={cert.tone}>{cert.label}</Badge></span>
    {/if}
    {#if rej}
      <span title="This agent installed {rej.version} and went back to its previous version{rej.reason ? `: ${rej.reason}` : ''}. It will not install {rej.version} again by itself; “Update now” tries it once more."><Badge tone="warn">update undone</Badge></span>
    {/if}
    {#if a.health?.suspended}
      <span title="Operator-suspended: this agent is not scanning or replicating (self-reported at its last check-in). It still polls for commands — resume it with the actions on the right."><Badge tone="warn">suspended</Badge></span>
    {/if}
    {#if c.sweeping.has(a.id)}
      <span title="A re-extract sweep is queued or running: the agent is re-running extraction over its existing index and re-emitting the metadata. It resumes across restarts, so this can stay up for hours on a large library."><Badge tone="accent">re-extracting</Badge></span>
    {/if}
    {#if c.rehashing.has(a.id)}
      <span title="A hash migration is queued or running: the agent is re-reading every indexed file in the 64-128 KiB band to correct hashes computed before the 2026-07-18 fix. Expect sustained disk/network I/O on that machine; it resumes across restarts, so this can stay up for hours."><Badge tone="accent">re-hashing</Badge></span>
    {/if}
    {#if a.health?.central_maintenance}
      <span title="This agent observed central's maintenance mode and paused its replication push; local scanning continues and its backlog drains when maintenance ends."><Badge tone="info">backing off</Badge></span>
    {/if}
    {#if a.health?.local_scan_paused}
      <span title="An operator paused scanning from THIS AGENT's own web UI (allowed by the local_scan_control policy key). Replication is unaffected. Resume it there, or revoke the permission here — the central Suspend action is a separate, stronger hold that a local resume cannot lift."><Badge tone="warn">paused locally</Badge></span>
    {/if}
    {#if a.health?.local_overrides}
      <span title={healthTitle(a)}><Badge tone="accent">local settings</Badge></span>
    {/if}
    {#if shareMapRejects(a) > 0}
      <span title="This agent skipped one or more malformed share-map entries, so those scan roots report no network location. A bad entry is never fatal (share hints are best-effort), which is why it needs saying here. Fix FILEARR_AGENT_SHARE_MAP where the agent is deployed, or the mapping in the agent's own roots editor."><Badge tone="warn">share map errors</Badge></span>
    {/if}
    {#if a.last_auth_mode === "mtls"}
      <span title="Central verified this agent's last authenticated request via the mTLS proxy path (client-certificate SAN identity) — observed server-side, not self-reported."><Badge tone="ok">mTLS</Badge></span>
    {:else if a.last_auth_mode === "bearer"}
      <span title="This agent's last authenticated request used the interim bearer (fingerprint) path — it has not been switched to the mTLS endpoint yet. See the mode-flip runbook (docs: TLS)."><Badge>bearer</Badge></span>
    {/if}
  </div>
{/snippet}

<!-- NAMES, not a picker: an agent can be in many groups, so the cell reports
     and the details panel edits. Global is left out deliberately — it is on
     every row, so printing it on every row is noise; the effective-config
     viewer names it where the provenance actually matters. -->
{#snippet agentGroupsCell(a: AgentOut)}
  <div class="flex flex-wrap gap-1">
    {#each c.groupsOf(a) as g (g.id)}
      <span title={`Priority ${g.priority} — a higher priority applies later and wins the keys it sets. Current version ${g.current_version}.`}><Badge>{g.name}</Badge></span>
    {:else}
      <span class="text-2xs text-muted" title="This agent is only in the implicit Global group, so it receives the fleet-wide baseline and nothing else.">Global only</span>
    {/each}
  </div>
{/snippet}

{#snippet agentVersionCell(a: AgentOut)}
  <div class="flex flex-wrap items-center gap-1 text-muted">
    <span class="font-mono text-xs">{a.agent_version ?? "—"}</span>
    {#if a.update_pending}
      <span title={`Updating to ${a.update_target ?? "the current central version"} at its next check-in`}><Badge tone="info">update queued</Badge></span>
    {:else if a.update_available && a.capabilities?.container}
      <span title={`A newer agent build exists (${a.update_target}). This agent runs in a container, which updates by pulling the new agent image on its host — central never swaps binaries inside a container.`}><Badge tone="warn">newer image available</Badge></span>
    {:else if a.update_available && a.update_hold}
      <span title={`${a.update_target} is available but this agent's policy holds it: ${a.update_hold}. The update action still applies it immediately (the click is the authorization).`}><Badge>update held</Badge></span>
    {:else if a.update_available}
      <span title={`Central offers ${a.update_target}`}><Badge tone="warn">update available</Badge></span>
    {/if}
  </div>
{/snippet}

{#snippet agentActionsCell(a: AgentOut)}
  <div class="flex flex-wrap justify-end gap-1">
    <Button
      size="sm"
      variant="ghost"
      aria-expanded={c.expanded === a.id}
      aria-controls={c.expanded === a.id ? c.detailsId(a.id) : undefined}
      data-details-for={a.id}
      title="Show what this agent can actually do (advertised capabilities + host tools) and which of its effective policy settings it will ignore."
      onclick={() => c.toggleDetail(a)}>{c.expanded === a.id ? "hide" : "details"}</Button>
    {#if actionGate(a.status) === "pending"}
      <!-- No bound certificate yet: a command would sit queued (the server
           refuses with agent_pending), so none is offered. Revoke still is. -->
      <span
        class="self-center text-2xs text-muted"
        title="This agent has enrolled but has not checked in with its certificate yet. Commands become available once it does.">waiting for first check-in</span>
      <Button size="sm" variant="danger" onclick={() => c.dropAgent(a.id, a.name)}>revoke</Button>
    {:else if actionGate(a.status) === "actions"}
      {#if a.update_available && !a.update_pending && !a.capabilities?.container}
        <Button
          size="sm"
          variant="ghost"
          disabled={c.updating[a.id]}
          title={`Queue an update to ${a.update_target} — applied at the agent's next check-in (~1 min)`}
          onclick={() => c.updateAgentNow(a.id, a.name)}>update</Button>
      {/if}
      <Button
        size="sm"
        variant="ghost"
        disabled={c.suspending[a.id]}
        title={a.health?.suspended
          ? "Queue a resume — the agent restarts scanning + replication at its next check-in (~1 min)"
          : "Queue a suspend — the agent stops scanning + replicating at its next check-in (~1 min); it keeps checking in so it can be resumed"}
        onclick={() => c.toggleSuspend(a)}>{a.health?.suspended ? "resume" : "suspend"}</Button>
      <Button
        size="sm"
        variant="ghost"
        disabled={c.maintaining[a.id]}
        title="Queue a local maintenance pass: compact the agent's index (VACUUM), prune already-replicated outbox rows, sweep stale temp files. Runs at its next check-in; follow it in the command history under this row's details."
        onclick={() => c.maintainAgent(a)}>maintain</Button>
      <Button
        size="sm"
        variant="ghost"
        disabled={c.reconciling[a.id]}
        title="Queue an immediate full-manifest consistency sweep: the agent checks each root's complete index against central and re-syncs any drift (deletions missed while offline included). Normally automatic — the agent also catches up at startup when its last sweep is overdue — this is the run-it-now handle. Sets the 'Last reconcile' watermark that gates recycle-bin purge of this agent's items."
        onclick={() => c.reconcileNow(a)}>{c.reconciling[a.id] ? "queuing…" : "reconcile"}</Button>
      <Button
        size="sm"
        variant="ghost"
        disabled={c.inventorying[a.id]}
        title="Queue one host inventory run now — the same command the group schedule fires: this agent's effective group collectors (stat / owner / perms / permissions …) over the group's paths or preset. Permission snapshots, the drift report and the item-detail Permissions section all come from this. Runs at the agent's next check-in (~1 min); follow it in the command history under this row's details."
        onclick={() => c.inventoryNow(a)}>{c.inventorying[a.id] ? "queuing…" : "inventory"}</Button>
      <Button
        size="sm"
        variant="ghost"
        disabled={c.reextracting[a.id] || c.sweeping.has(a.id)}
        title="Re-run extraction across this agent's EXISTING index and re-emit the metadata — the catch-up for items scanned before extraction (or before ffprobe/exiftool/poppler/tesseract) was available on that host. Only extracted metadata is re-sent; file contents never leave the agent. Resumable, and a repeat run at an unchanged extraction configuration does nothing."
        onclick={() => c.reextract(a)}>{c.sweeping.has(a.id) ? "sweeping…" : "re-extract"}</Button>
      <!-- QH-T6, next to re-extract because they are the same SHAPE of action
           (an hours-long resumable sweep of the agent's existing index) even
           though they repair different things. The band/max_items knobs live
           in the expanded detail panel: the default IS the answer for almost
           everyone, and putting three number boxes in a table cell would imply
           otherwise. -->
      <Button
        size="sm"
        variant="ghost"
        disabled={c.rehashingNow[a.id] || c.rehashing.has(a.id)}
        title="Re-read every indexed file between 64 KiB and 128 KiB on this agent and correct its hashes. Files in that band were under-hashed before 2026-07-18 (only the first 64 KiB was read), which produced false duplicate detections; the agent's ordinary scan will never revisit them, because their size and modification time have not changed. Re-reads whole files for hours — only the rows whose hash is actually wrong are re-sent, and file contents never leave the agent. Open 'details' to change the size band."
        onclick={() => c.rehashSweep(a)}>{c.rehashing.has(a.id) ? "re-hashing…" : "re-hash"}</Button>
      <Button size="sm" variant="danger" onclick={() => c.dropAgent(a.id, a.name)}>revoke</Button>
    {/if}
    <Button
      size="sm"
      variant="danger"
      title="Hard delete — only while the agent owns no libraries/items"
      onclick={() => c.purgeAgent(a.id, a.name)}>delete</Button>
  </div>
  {#if c.rowErr[a.id]}
    <Alert tone="danger" class="mt-1 text-left" onDismiss={() => (c.rowErr[a.id] = "")}>{c.rowErr[a.id]}</Alert>
  {/if}
{/snippet}

<!-- Status header: fleet count tiles (auto-refresh ~15s) -->
<div class="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
  <div class="rounded-panel border border-border p-3">
    <div class="flex items-center gap-2 text-xs text-muted">
      <span class="h-2 w-2 rounded-full bg-ok"></span>Connected
    </div>
    <div class="mt-1 text-3xl font-bold tabular-nums text-ok">{c.summary?.connected ?? "—"}</div>
  </div>
  <div class="rounded-panel border border-border p-3">
    <div class="flex items-center gap-2 text-xs text-muted">
      <span class="h-2 w-2 rounded-full bg-muted"></span>Disconnected
    </div>
    <div class="mt-1 text-3xl font-bold tabular-nums text-muted">{c.summary?.disconnected ?? "—"}</div>
  </div>
  <div class="rounded-panel border border-border p-3">
    <div class="flex items-center gap-2 text-xs text-muted">
      <span class="h-2 w-2 rounded-full bg-warn"></span>Pending
    </div>
    <div class="mt-1 text-3xl font-bold tabular-nums text-warn">{c.summary?.pending ?? "—"}</div>
  </div>
  <div class="rounded-panel border border-border p-3">
    <div class="flex items-center gap-2 text-xs text-muted">
      <span class="h-2 w-2 rounded-full bg-danger"></span>Revoked
    </div>
    <div class="mt-1 text-3xl font-bold tabular-nums text-danger">{c.summary?.revoked ?? "—"}</div>
  </div>
</div>
{#if c.summary}
  <p class="mt-1 text-xs text-muted">{c.summary.total} agent(s) total.</p>
{/if}

<!-- Per-agent detail panel: what this agent can DO (its advertised capability
     + host-tool matrix) versus what its effective policy asks of it, and —
     the point of the whole surface — the settings it will therefore ignore.
     Rendered below the agents table, keyed by the expanded row. -->
{#snippet agentDetail(a: AgentOut)}
  {@const caps = capsOf(a)}
  {#snippet toolNameCell(t: AgentAboutTool)}
    {#if t.url}
      <a class="text-accent-text underline" href={t.url} target="_blank" rel="noreferrer noopener">{t.name}</a>
    {:else}
      <span>{t.name}</span>
    {/if}
    <div class="text-muted">{orUnknown(t.purpose, "purpose not published")}</div>
  {/snippet}
  {#snippet toolVersionCell(t: AgentAboutTool)}
    {@const cell = agentToolCell(t)}
    <span class={ABOUT_TONE_CLASS[cell.tone]} title={cell.hint}>{cell.text}</span>
  {/snippet}
  {#snippet toolPathCellView(t: AgentAboutTool)}
    {@const path = toolPathCell(t)}
    <span class="break-all font-mono {ABOUT_TONE_CLASS[path.tone]}" title={path.hint}>{path.text}</span>
  {/snippet}
  {#snippet toolStatusCell(t: AgentAboutTool)}
    <!-- The chip comes from ./hostTools, the SAME helper the capability row
         uses: one verdict vocabulary, one set of tooltips, no third opinion
         invented here. -->
    {@const chip = toolChip(t.name, caps, a.tool_verdicts, c.toolMinimums)}
    <span title={chip.title}><Badge tone={TOOL_CHIP_TONE[chip.tone]}>{t.verdict}{t.verdict === "outdated" ? " ⚠" : ""}</Badge></span>
  {/snippet}
  {#snippet modulePathCell(m: AgentAboutModule)}
    <a class="break-all font-mono text-accent-text underline" href={m.url} target="_blank" rel="noreferrer noopener">{m.path}</a>
  {/snippet}
  {#snippet cmdKindCell(r: CommandRow)}
    <span class="font-medium">{r.kind}</span>
  {/snippet}
  {#snippet cmdStateCell(r: CommandRow)}
    <Badge tone={r.tone}>{r.state}</Badge>
  {/snippet}
  {#snippet cmdCreatedCell(r: CommandRow)}
    <span class="text-muted">{r.created}</span>
  {/snippet}
  {#snippet cmdFinishedCell(r: CommandRow)}
    <span class="text-muted">{r.finished}</span>
  {/snippet}
  {#snippet cmdReasonCell(r: CommandRow)}
    <span class="break-words {r.tone === 'danger' ? 'text-danger' : 'text-muted'}">{r.reason}</span>
  {/snippet}
  {#snippet cmdActionsCell(r: CommandRow)}
    {#if r.cancellable}
      <Button
        size="sm"
        variant="ghost"
        disabled={!!c.cmdCancelling[r.id]}
        onclick={() => c.cancelCommand(a, r)}>{c.cmdCancelling[r.id] ? "Cancelling…" : "Cancel"}</Button>
    {/if}
    {#if c.cmdCancelErr[r.id]}
      <Alert tone="danger" class="mt-1 text-left" onDismiss={() => (c.cmdCancelErr[r.id] = "")}>{c.cmdCancelErr[r.id]}</Alert>
    {/if}
  {/snippet}
  {#snippet moduleVersionCell(m: AgentAboutModule)}
    <span class="font-mono text-muted">{orUnknown(m.version, "version unknown")}</span>
  {/snippet}

  <div class="flex flex-col gap-3 rounded-control border border-border p-3 text-xs">
    <!-- Capability advertisement -->
    <div class="flex flex-wrap items-center gap-2">
      <span class="font-medium text-muted">Capabilities</span>
      {#if caps === null}
        <span class="text-muted">
          Not reported yet — an agent advertises its capabilities on its command
          poll (about a minute after it starts).
        </span>
      {:else}
        {#if caps.extract === true}
          <span title="This agent runs the content-extraction pass locally and ships the result with its replication events. Central never opens a file on an agent host.">
            <Badge tone="ok">extraction{caps.extract_schema ? ` · schema ${caps.extract_schema}` : ""}</Badge>
          </span>
        {:else}
          <span title="This agent advertises no extraction pass — extraction is unavailable on the host. Its items carry identity only (path/size/mtime/hashes).">
            <Badge>no extraction</Badge>
          </span>
        {/if}
        {#each CAPABILITY_TOOLS as tool (tool)}
          <!-- The chip carries a VERDICT, not just presence (2026-08-11).
               "present" and "present and good enough" are different answers:
               a tesseract 4.1.1 and a 5.3.4 used to render as the same green
               chip, and the version alone did not help anyone who does not
               carry upstream's release history in their head. Central judges
               (`tool_verdicts`), ./hostTools turns that into a tone + tooltip,
               and `unknown` is styled like neither good nor bad news because
               an ffmpeg git build is usually the newest one in the fleet. -->
          {@const chip = toolChip(tool, caps, a.tool_verdicts, c.toolMinimums)}
          <!-- The version stays INLINE rather than tooltip-only: it is the
               fact an operator compares across rows. -->
          <span title={chip.title}>
            <Badge tone={TOOL_CHIP_TONE[chip.tone]}>{chip.label}{chip.verdict === "outdated" ? " ⚠" : ""}</Badge>
          </span>
        {/each}
        {#if caps.formats?.length}
          <span class="text-muted">formats:</span>
          {#each new Set(caps.formats) as f (f)}
            <Badge>{f}</Badge>
          {/each}
        {/if}
      {/if}
    </div>

    <!-- Health snapshot: the same lines the Online column's tooltip carries,
         shown in full here so they are readable without hovering. -->
    <div class="border-t border-border pt-2">
      <span class="font-medium text-muted">Health</span>
      <ul class="mt-1 flex flex-col gap-0.5 text-muted">
        {#each healthTitle(a).split("\n") as line, i (i)}
          <li>{line}</li>
        {/each}
      </ul>
    </div>

    <!-- Configuration-group membership. A FULL-REPLACE editor: tick the
         groups this agent should be in and save once. Global is shown ticked
         and disabled because membership in it is implicit — there are no join
         rows for it and the endpoint 400s if its id is submitted. -->
    <div class="border-t border-border pt-2">
      <div class="flex flex-wrap items-center gap-2">
        <span class="font-medium text-muted">Configuration groups</span>
        <span class="text-muted">
          applied in priority order, lowest first — the last group to set a key wins it
        </span>
      </div>
      <div class="mt-1.5 flex flex-wrap gap-2">
        {#each c.groups as g (g.id)}
          <Checkbox
            size="sm"
            class="rounded-control border border-border px-2 py-1"
            label={g.name}
            description={g.is_system ? `p${g.priority} · always` : `p${g.priority}`}
            title={g.is_system
              ? "The permanent Global group. Every agent is a member and it always applies first, so it is the fleet-wide baseline every other group overrides. It cannot be left."
              : `Priority ${g.priority} — a higher priority applies later and wins any key it sets. ${g.member_count} member agent(s).`}
            checked={g.is_system || c.memberIds(a).includes(g.id)}
            disabled={g.is_system || c.savingMembers[a.id] || a.status === "revoked"}
            onchange={(e) => c.toggleMembership(a, g.id, e.currentTarget.checked)} />
        {/each}
      </div>
      {#if c.membersDirty(a)}
        <div class="mt-1.5 flex items-center gap-2">
          <Button size="sm" variant="primary" disabled={c.savingMembers[a.id]} onclick={() => c.saveMembership(a)}>
            {c.savingMembers[a.id] ? "Saving…" : "Save membership"}
          </Button>
          <Button size="sm" variant="ghost" onclick={() => delete c.memberDraft[a.id]}>discard</Button>
        </div>
      {/if}
      {#if c.memberErr[a.id]}
        <Alert tone="danger" class="mt-1.5" onDismiss={() => (c.memberErr[a.id] = "")}>{c.memberErr[a.id]}</Alert>
      {/if}
    </div>

    <!-- Effective extraction policy + the ignored-settings verdict -->
    <div class="border-t border-border pt-2">
      <span class="font-medium text-muted">Effective content-extraction settings</span>
      {#if c.effLoading[a.id]}
        <StateBlock state="loading" compact message="Loading the effective configuration…" />
      {:else if c.effError[a.id]}
        <StateBlock
          state="error"
          compact
          message="Could not load the effective configuration: {c.effError[a.id]}"
          onRetry={() => c.loadEffective(a.id)} />
      {:else if c.effective[a.id]}
        {@const eff = c.effective[a.id]}
        {@const merged = policyOf(eff)}
        {@const ignored = ignoredPolicySettings(merged, caps)}
        <div class="mt-1 flex flex-wrap gap-x-5 gap-y-1">
          {#each EXTRACTION_FIELDS as f (f.key)}
            <span class="text-muted">
              <code class="font-mono text-2xs">{f.key}</code>
              <b class="text-fg">{fmtPolicyValue(merged[f.key])}</b>
              <span>({provenanceFor(eff.provenance, eff.groups, "policy", f.key)})</span>
            </span>
          {/each}
        </div>
        {#if ignored.length}
          <div class="mt-2 flex flex-wrap items-center gap-2">
            <span class="text-muted">This agent will ignore:</span>
            {#each ignored as ig (ig.key)}
              <span title={`${ig.key} is set in this agent's effective configuration, but ${ig.reason}. The agent logs the ignored setting once and carries on.`}>
                <Badge tone="warn">{ig.key} — {ig.reason}</Badge>
              </span>
            {/each}
          </div>
        {:else if caps !== null}
          <p class="mt-2 text-ok">
            Nothing in this agent's effective configuration is beyond what it advertises.
          </p>
        {/if}
      {/if}
    </div>

    <!-- The FULL effective configuration: every merged key with the group and
         version that supplied it. Opt-in inside an already-expanded panel —
         ~40 keys with badges is a wall, and the extraction summary above
         answers the common question on its own. -->
    {#if c.effective[a.id]}
      {@const eff = c.effective[a.id]}
      <div class="border-t border-border pt-2">
        <div class="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant="ghost"
            aria-expanded={!!c.effFull[a.id]}
            title="Every key of the document this agent receives on its next poll, after all of its groups have been merged — with the group and version each value came from."
            onclick={() => c.toggleEffFull(a.id)}>
            <span aria-hidden="true">{c.effFull[a.id] ? "▾" : "▸"}</span> Effective configuration
          </Button>
          <span class="text-muted" title="The delivered generation: max(version seq) across the group snapshots that composed this document. The agent echoes it back on its next poll.">
            generation <b class="tabular-nums text-fg">{eff.generation}</b>
          </span>
          {#if eff.confirmed_generation !== eff.generation}
            <span title={`This agent last confirmed generation ${eff.confirmed_generation ?? "none"}. A poll (~1 min) or an offline agent explains a brief lag; a persistent one means it is not reaching central.`}>
              <Badge tone="warn">agent has not confirmed latest (at {eff.confirmed_generation ?? "none"})</Badge>
            </span>
          {:else}
            <span title="The agent has echoed back this exact generation, so what is shown below is what it is running.">
              <Badge tone="ok">confirmed</Badge>
            </span>
          {/if}
          <span class="font-mono text-muted" title="First 12 hex of the sha256 over the canonical document — the same hash that rides the delivery ETag.">{eff.hash}</span>
        </div>

        {#if c.effFull[a.id]}
          <!-- Computed ONCE for the whole report: the verdict walks the tool
               matrix, and re-deriving it per field would run it ~30 times. -->
          {@const merged = policyOf(eff)}
          {@const ignoredKeys = new Set(
            ignoredPolicySettings(merged, caps).map((ig) => ig.key),
          )}
          <!-- Contributing layers, in merge order. Naming them (and their
               versions) is what makes a surprising value traceable. -->
          <div class="mt-1.5 flex flex-wrap items-center gap-1.5">
            <span class="text-muted">Layers:</span>
            {#each eff.groups as g, i (g.id)}
              {#if i > 0}<span class="text-muted" aria-hidden="true">→</span>{/if}
              <span title={`Priority ${g.priority}, version ${g.version_used}${g.via_rollout ? " — delivered by a phased rollout this agent's bucket is covered by, so other members of the same group may still be on the previous version" : ""}.`}>
                <Badge>{g.name} v{g.version_used}{g.via_rollout ? " · rollout" : ""}</Badge>
              </span>
            {/each}
          </div>

          {#each POLICY_SECTIONS as section (section.id)}
            {@const fields = POLICY_FIELDS.filter((f) => f.section === section.id)}
            <div class="mt-2">
              <span class="font-medium text-muted">{section.label}</span>
              <div class="mt-1 grid gap-x-4 gap-y-1 md:grid-cols-2">
                {#each fields as f (f.key)}
                  <div class="flex flex-wrap items-baseline gap-1.5">
                    <code class="font-mono text-2xs text-muted">{f.key}</code>
                    <b class="break-all text-fg">{fmtPolicyValue(merged[f.key])}</b>
                    <span title="The group version that supplied this value. 'built-in default' means no group sets the key, so the agent's own default applies.">
                      <Badge>{provenanceFor(eff.provenance, eff.groups, "policy", f.key)}</Badge>
                    </span>
                    {#if ignoredKeys.has(f.key)}
                      {@render notEnforced(`This agent cannot honour ${f.key} — see the ignored-settings chips above.`)}
                    {/if}
                  </div>
                {/each}
              </div>
            </div>
          {/each}

          {#if extraPolicyKeys(eff).length}
            <div class="mt-2">
              <span class="font-medium text-muted">Other delivered keys</span>
              <span class="text-muted"> — set by a group but not modelled by this console</span>
              <div class="mt-1 grid gap-x-4 gap-y-1 md:grid-cols-2">
                {#each extraPolicyKeys(eff) as key (key)}
                  <div class="flex flex-wrap items-baseline gap-1.5">
                    <code class="font-mono text-2xs text-muted">{key}</code>
                    <b class="break-all text-fg">{fmtPolicyValue(merged[key])}</b>
                    <Badge>{provenanceFor(eff.provenance, eff.groups, "policy", key)}</Badge>
                  </div>
                {/each}
              </div>
            </div>
          {/if}

          <!-- The settings half, delivered under the document's `group` key. -->
          <div class="mt-2">
            <span class="font-medium text-muted">Group settings</span>
            <span class="text-muted"> — delivered under <code class="font-mono">group</code></span>
            {#if Object.keys(settingsOf(eff)).length === 0}
              <p class="mt-1 text-muted">No group supplies any settings — the agent uses its own configuration.</p>
            {:else}
              <div class="mt-1 grid gap-x-4 gap-y-1 md:grid-cols-2">
                {#each Object.entries(settingsOf(eff)) as [key, value] (key)}
                  <div class="flex flex-wrap items-baseline gap-1.5">
                    <code class="font-mono text-2xs text-muted">{key}</code>
                    <b class="break-all text-fg">{fmtPolicyValue(value)}</b>
                    <Badge>{provenanceFor(eff.provenance, eff.groups, "settings", key)}</Badge>
                  </div>
                {/each}
              </div>
            {/if}
          </div>
        {/if}
      </div>
    {/if}

    <!-- Hash-migration knobs (QH-T6). Advanced by placement, not by a fold:
         three small number boxes that only matter if the operator is doing
         the opt-in wide backfill, sitting next to the row action they modify.
         Left blank they are absent from the request and the defect band
         applies, which is what the overwhelming majority of runs want. -->
    <div class="border-t border-border pt-2">
      <div class="flex flex-wrap items-end gap-3">
        <span
          class="font-medium text-muted"
          title="Bounds for this agent's 're-hash' action. The default is the defect band — files between 65,537 and 131,072 bytes, the only sizes the pre-2026-07-18 hasher got wrong. A file of 65,536 bytes or less was already hashed in full and is correct; above 131,072 bytes the hash was sampled then and is sampled now, so neither is worth re-reading.">
          Re-hash band
        </span>
        <Field label="min" class="w-28">
          <Input
            size="sm"
            type="number"
            min="1"
            max="131072"
            placeholder="65537"
            bind:value={
              () => c.bandOf(a.id).min,
              (v) => (c.rehashBand[a.id] = { ...c.bandOf(a.id), min: String(v ?? "") })
            } />
        </Field>
        <Field label="max" class="w-28">
          <Input
            size="sm"
            type="number"
            min="1"
            max="131072"
            placeholder="131072"
            bind:value={
              () => c.bandOf(a.id).max,
              (v) => (c.rehashBand[a.id] = { ...c.bandOf(a.id), max: String(v ?? "") })
            } />
        </Field>
        <Field label="max files" class="w-28">
          <Input
            size="sm"
            type="number"
            min="1"
            placeholder="all"
            title="Stop after this many candidate files and leave the cursor there; the next run resumes from it. Leave blank to sweep the whole band in one command."
            bind:value={
              () => c.bandOf(a.id).items,
              (v) => (c.rehashBand[a.id] = { ...c.bandOf(a.id), items: String(v ?? "") })
            } />
        </Field>
      </div>
      <p class="mt-1 text-2xs text-muted">
        Widening the floor to 1 runs the separate small-file content-hash
        backfill instead — roughly ten times the reads, for exact identity on
        files that were never mis-hashed. Not the default for that reason.
      </p>
    </div>

    <!-- Command history (I21): what the row actions queued and what became of
         them. Newest first, re-read on every poll while the row is open. -->
    <div class="border-t border-border pt-2">
      <span class="font-medium text-muted">Command history</span>
      <span class="text-muted">
        — commands queued for this agent, newest first. A queued command runs at
        the agent's next check-in and can be cancelled until then.
      </span>
      <DataTable
        class="mt-1"
        caption="Command history of {a.name}"
        captionHidden
        columns={[
          { key: "kind", label: "Command", cell: cmdKindCell },
          { key: "state", label: "State", cell: cmdStateCell },
          { key: "created", label: "Queued", cell: cmdCreatedCell },
          { key: "finished", label: "Finished", cell: cmdFinishedCell },
          { key: "reason", label: "Failure reason", cell: cmdReasonCell },
          { key: "actions", label: "Actions", align: "right", cell: cmdActionsCell },
        ]}
        rows={(c.cmdHistory[a.id] ?? []).map(commandRow)}
        rowKey={(r) => r.id}
        loading={!!c.cmdLoading[a.id]}
        error={c.cmdError[a.id] || null}
        onRetry={() => c.refreshCommands(a.id)}
        emptyMessage="No commands have been queued for this agent." />
      {#if c.cmdMore[a.id]}
        <Button
          size="sm"
          variant="ghost"
          class="mt-1"
          disabled={!!c.cmdOlderBusy[a.id]}
          onclick={() => c.olderCommands(a.id)}>{c.cmdOlderBusy[a.id] ? "Loading…" : "Show older commands"}</Button>
      {/if}
    </div>

    <!-- About / versions: what this agent IS, as opposed to what it can do.
         A third opt-in disclosure for the same reason as the one above — it
         is long, and it answers a deliberate investigation ("which exiftool
         is actually on that box, and how old is it") rather than the
         at-a-glance question the chips at the top already answer. -->
    <div class="border-t border-border pt-2">
      <div class="flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          variant="ghost"
          aria-expanded={!!c.aboutOpen[a.id]}
          title="This agent's build stack, its Go module dependencies, and its host tools with version, resolved path and how each measures up to the recommended minimum. All self-reported on its command poll — central never queries an agent."
          onclick={() => c.toggleAbout(a)}>
          <span aria-hidden="true">{c.aboutOpen[a.id] ? "▾" : "▸"}</span> About / versions
        </Button>
        {#if c.about[a.id]}
          <Button
            size="sm"
            variant="ghost"
            title="Copy the whole report as a Markdown table — paste it straight into a bug report."
            onclick={() => c.copyAbout(a)}>Copy as Markdown</Button>
          {#if c.aboutCopied === a.id}
            <span class="text-2xs text-accent-text" role="status">copied</span>
          {/if}
        {/if}
      </div>

      {#if c.aboutOpen[a.id]}
        {#if c.aboutLoading[a.id]}
          <StateBlock state="loading" compact message="Loading this agent's About report…" />
        {:else if c.aboutError[a.id]}
          <StateBlock
            state="error"
            compact
            message="Could not load this agent's About report: {c.aboutError[a.id]}"
            onRetry={() => c.loadAbout(a)} />
        {:else if c.about[a.id]}
          {@const rep = c.about[a.id]}
          {@const mods = modulesSummary(rep)}
          {#if !rep.reported}
            <!-- Not an error and not zeros: an enrolled agent that has not
                 polled yet genuinely has nothing to report, and saying so is
                 a different statement from "everything is absent". -->
            <p class="mt-1 text-muted">
              This agent has never sent a capability advertisement — it has not polled
              yet (a fresh enrollment). Nothing below is missing; there is nothing yet
              to report.
            </p>
          {/if}

          <!-- Build stack -->
          <div class="mt-2 grid gap-x-6 gap-y-1 md:grid-cols-2">
            {#each buildRows(rep) as row (row.label)}
              <div class="flex flex-wrap items-baseline gap-1.5" title={row.hint}>
                <span class="text-muted">{row.label}</span>
                <b class="break-all font-mono text-2xs text-fg">{row.value}</b>
              </div>
            {/each}
          </div>

          <!-- Hash migration (QH-T6). Sits directly under the build stack
               rather than in a fold: it is ONE line, it is the only place this
               fact exists (central cannot derive an agent's hash provenance
               from the catalogue — it holds none for agent-owned rows), and
               "has this box been migrated" is a question an operator arrives
               with rather than one they discover. -->
          {@const rehash = rehashCell(rep)}
          <div class="mt-3 flex flex-wrap items-baseline gap-1.5">
            <span
              class="text-muted"
              title="The 2026-07-18 fix corrected a defect where a file between 64 KiB and 128 KiB had only its first 64 KiB hashed, so different files with matching headers looked like duplicates. Stored hashes were NOT corrected by that fix: this agent's scan re-hashes a file only when its size or modification time changes, so a stable file in that band keeps its wrong hash until this migration runs.">
              Hash migration
            </span>
            <b class={ABOUT_TONE_CLASS[rehash.tone]} title={rehash.hint}>{rehash.text}</b>
            {#if rep.rehash?.fp}
              <span
                class="font-mono text-2xs text-muted"
                title="The scheme and size band this cursor belongs to. A repeat sweep at the same fingerprint short-circuits; changing the band, or a future change to the hashing itself, invalidates it and re-sweeps.">{rep.rehash.fp}</span>
            {/if}
          </div>

          <!-- Host tools: version · location · verdict. The three things the
               boolean matrix above cannot say. -->
          <div class="mt-3">
            <span class="font-medium text-muted">Host tools on this agent</span>
            <span class="text-muted">
              — the resolved path is which copy the agent will actually run; the agent
              only ever resolves tools from machine-wide, admin-writable locations
            </span>
            <DataTable
              class="mt-1"
              caption="Host tools on {a.name}"
              captionHidden
              columns={[
                { key: "name", label: "Tool", cell: toolNameCell },
                { key: "version", label: "Version", cell: toolVersionCell },
                { key: "path", label: "Location", cell: toolPathCellView },
                { key: "verdict", label: "Status", cell: toolStatusCell },
              ]}
              rows={rep.host_tools}
              rowKey={(t) => t.name}
              emptyMessage="Not reported. The agent sends its host tools with its capability advertisement on its next poll." />
          </div>

          <!-- Go modules: collapsed by default (it is ~120 rows), and when the
               agent trimmed it to fit its poll budget the row SAYS SO rather
               than rendering an empty table that reads as "no dependencies". -->
          <div class="mt-3">
            <div class="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                variant="ghost"
                aria-expanded={!!c.modulesOpen[a.id]}
                disabled={!rep.modules?.length}
                title="Every Go module linked into this agent binary. A Go binary is statically linked, so this list IS what is running — not a manifest of what was requested."
                onclick={() => (c.modulesOpen[a.id] = !c.modulesOpen[a.id])}>
                <span aria-hidden="true">{c.modulesOpen[a.id] ? "▾" : "▸"}</span> Go modules
              </Button>
              <span class={ABOUT_TONE_CLASS[mods.tone]} title={mods.hint}>{mods.text}</span>
            </div>
            {#if c.modulesOpen[a.id] && rep.modules?.length}
              <ScrollRegion label="Go modules of {a.name}" class="mt-1 max-h-80">
                <DataTable
                  caption="Go modules of {a.name}"
                  captionHidden
                  columns={[
                    { key: "path", label: "Module", cell: modulePathCell },
                    { key: "version", label: "Version", cell: moduleVersionCell },
                  ]}
                  rows={rep.modules}
                  rowKey={(m) => m.path} />
              </ScrollRegion>
            {/if}
          </div>
        {/if}
      {/if}
    </div>
  </div>
{/snippet}

<!-- Registered agents: in a big fleet it is the longest element, and it pages
     server-side (AGENTS_PAGE per window) so thousands of agents never land in
     one response. -->
<h3 class="mt-8 font-medium">Registered agents</h3>
<p class="mt-1 text-xs text-muted">
  Every agent is in the permanent <b>Global</b> group plus any configuration
  groups you add it to. They layer in priority order — the lowest priority
  applies first and the last group to set a key wins it — so a value shown in
  one group is not necessarily the value an agent receives. Open a row's
  <b>details</b> to change its membership and to read its merged, per-key
  effective configuration. Changes land on the agent's next poll.
</p>
<!-- Sorts on the server (P9 T5): column keys are GET /agents sort keys, the
     Online column orders by last seen, and the sort rides the hash query. -->
<DataTable
  class="mt-2"
  caption="Registered agents"
  captionHidden
  columns={[
    { key: "name", label: "Name", sortable: true, cell: agentNameCell },
    { key: "hostname", label: "Hostname", sortable: true, cell: agentHostCell },
    { key: "platform", label: "Platform", sortable: true, cell: agentPlatformCell },
    { key: "status", label: "Status", sortable: true, cell: agentStatusCell },
    { key: "last_seen", label: "Online", sortable: true, cell: agentOnlineCell },
    { key: "groups", label: "Config groups", cell: agentGroupsCell },
    { key: "version", label: "Version", sortable: true, cell: agentVersionCell },
    { key: "actions", label: "Actions", align: "right", cell: agentActionsCell },
  ]}
  serverSort
  bind:sort={() => c.agentsSort, (s) => void c.setAgentsSort(s)}
  rows={c.agents}
  rowKey={(a) => a.id}
  loading={!c.agentsLoaded}
  emptyMessage="No agents registered. Enrol an agent to see it here." />
{#if c.agentsTotal > 0}
  <!-- The Config groups column's legend (it used to be a header tooltip). -->
  <p class="mt-2 text-xs text-muted">
    <b>Config groups</b> lists the configuration groups each agent belongs to,
    in merge order (lowest priority first). Global is implicit on every agent
    and is not listed. Edit membership in the row's details panel — an agent
    can be in any number of groups and they layer per key.
  </p>
  <div class="mt-2 flex flex-wrap items-center gap-3 text-xs text-muted">
    <span>
      {c.agentsOffset + 1}–{Math.min(c.agentsOffset + AGENTS_PAGE, c.agentsTotal)} of {c.agentsTotal}
    </span>
    <Button size="sm" onclick={() => c.agentsPage(-1)} disabled={c.agentsOffset === 0}>Prev</Button>
    <Button size="sm" onclick={() => c.agentsPage(1)} disabled={c.agentsOffset + AGENTS_PAGE >= c.agentsTotal}>Next</Button>
  </div>
{/if}
{#each c.agents as a (a.id)}
  {#if c.expanded === a.id}
    <section id={c.detailsId(a.id)} aria-labelledby="{c.detailsId(a.id)}-heading" class="mt-3">
      <div class="mb-2 flex items-center gap-2">
        <h4 id="{c.detailsId(a.id)}-heading" tabindex="-1" class="text-sm font-semibold">Details — {a.name}</h4>
        <span class="grow"></span>
        <Button size="sm" variant="ghost" onclick={() => c.hideDetail(a)}>Hide</Button>
      </div>
      {@render agentDetail(a)}
    </section>
  {/if}
{/each}
