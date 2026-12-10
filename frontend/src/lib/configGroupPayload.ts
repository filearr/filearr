// The config-group dialog's form <-> wire rules (P8 Task 9), DOM-free so the
// data-loss cases are Node-tested:
//   * settingsToForm / buildSettings: the typed `settings` section both ways,
//     including number boxes that empty to null (C3) and an inventory block
//     that is kept when it was stored or any of its fields is set, so an
//     explicit "inventory off" round-trips (I20);
//   * groupSaveBody: create vs PATCH. The PATCH carries `if_version` (the
//     `latest_version` the editor was filled from), sends name/priority/
//     description only when changed (an explicit null clears the description)
//     and the document only when it changed — a metadata edit is never a
//     publish, so it is never blocked by a live rollout (I19, I26);
//   * groupConflict: the two structured 409s the dialog offers a way out of;
//   * reorderedIds: the full ordered id list the reorder endpoint takes.

import type {
  AuditConfig,
  ConfigGroupIn,
  ConfigGroupOut,
  ConfigGroupUpdateIn,
  GroupSettings,
  InventoryConfig,
  PermissionsConfig,
  RolloutTier,
  ScanSelection,
} from "./api";
import { ApiError, errorCode } from "./apiErrors.ts";
import {
  blankPolicyForm,
  buildPolicyDoc,
  formFromDoc,
  passthroughFromDoc,
  type AgentPolicyDoc,
  type PolicyFormState,
} from "./agentPolicyDoc.ts";
import { intOrNull } from "./numInput.ts";

export type SelRow = {
  preset: string;
  pathsText: string;
  includeText: string;
  excludeText: string;
  enabled: boolean;
};

/** What the dialog was opened from (null = create): the baseline for the
 *  changed-fields PATCH. */
export type GroupOrig = {
  name: string;
  description: string;
  priority: number;
  settings: GroupSettings;
  policy: AgentPolicyDoc;
};

/** The `settings` half of the form. */
export type SettingsFields = {
  logLevel: string;
  /** Write the inventory block even when every field in it is at its default
   *  (inventory off, nothing to walk). Seeded from "the stored document had
   *  one": a block — even all-off — replaces a lower-priority group's whole
   *  inventory block for shared members, so it is how a group switches
   *  inventory OFF. */
  invWrite: boolean;
  inventoryEnabled: boolean;
  collectorsText: string;
  invScheduleCron: string;
  /** Clock the inventory schedule is read against: "" = UTC, an IANA zone
   *  name, or "agent" = each member agent's own local time. */
  invScheduleTz: string;
  invInheritScanPaths: boolean;
  /** type="number" bind:value — a number, or null when emptied (= agent default). */
  invMaxEntries: number | null;
  invPathsText: string;
  invPreset: string;
  selections: SelRow[];
  /** The stored document had `scan_selections: []` — an explicit "no
   *  selections" that overrides a lower group's. Kept while the list stays
   *  empty; a removed non-empty list still means "not set here". */
  selectionsEmptyStored: boolean;
  // tri-state local-surface gates: "" = inherit, "on" | "off" explicit
  webUI: string;
  localAccess: string;
  authRequired: string;
  // --- W7 permissions collector (advanced; omitted entirely unless
  // `permsConfigured`, so a group that never touches it keeps a minimal doc) --
  permsConfigured: boolean;
  permsEnabled: boolean;
  permsResolveNames: boolean;
  permsIncludeInherited: boolean;
  permsIncludeEffective: boolean;
  permsExcludeWellKnown: boolean;
  permsCollectShareAcls: boolean;
  permsExcludePrincipalsText: string;
  auditConfigured: boolean;
  auditEnabled: boolean;
  auditRetain: number;
  auditAlertOnChange: boolean;
  auditWatchPathsText: string;
};

export type GroupForm = SettingsFields & {
  id: string | null; // null = create
  /** Global: name + priority are immutable server-side (409), so the fields
   *  render disabled rather than letting an operator author a rejected save. */
  isSystem: boolean;
  currentVersion: number;
  /** `latest_version` from the response the form was filled from — sent as
   *  `if_version`, so a publish made since (even one behind a rollout, or a
   *  cancelled rollout's) is a 409 instead of a silent overwrite. */
  latestVersion: number;
  memberCount: number;
  name: string;
  description: string;
  /** Merge rank. LOWER applies first, so a HIGHER number wins a contested key. */
  priority: number;
  /** Free-text note stored on the published snapshot — the only place a
   *  "why" survives into the version history. */
  note: string;
  /** The POLICY section of the group document: tri-state per key, plus the
   *  keys this console does not model, preserved verbatim. See
   *  ./agentPolicyDoc — dropping a forward-compat key is silent data loss. */
  policyForm: PolicyFormState;
  policyPassthrough: Record<string, unknown>;
  /** What was stored when the dialog opened — drives the unknown/unparsed
   *  key callouts and the raw-JSON escape hatch. */
  storedPolicy: AgentPolicyDoc;
  orig: GroupOrig | null;
};

/** Field defaults mirror filearr.agent_config.PermissionsConfig / AuditConfig
 *  so an operator who ticks "configure" starts from the same posture the
 *  backend would apply. */
export const PERMS_DEFAULTS = {
  permsConfigured: false,
  permsEnabled: false,
  permsResolveNames: true,
  permsIncludeInherited: false,
  permsIncludeEffective: false,
  permsExcludeWellKnown: true,
  permsCollectShareAcls: false,
  permsExcludePrincipalsText: "",
  auditConfigured: false,
  auditEnabled: false,
  auditRetain: 10,
  auditAlertOnChange: false,
  auditWatchPathsText: "",
};

/** Mirrors the agent's inventory.max_entries bound (and the input's min/max). */
export const INV_MAX_ENTRIES = { min: 1000, max: 5_000_000 };

export const splitLines = (t: string): string[] =>
  t.split("\n").map((x) => x.trim()).filter(Boolean);
export const splitTags = (t: string): string[] =>
  t.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);
const toTri = (v: boolean | null | undefined): string =>
  v === true ? "on" : v === false ? "off" : "";

/** The `settings` section as form fields. Absent keys get the form's
 *  "not set" values; an absent inventory block leaves `invWrite` off. */
export function settingsToForm(settings: GroupSettings | null | undefined): SettingsFields {
  const s = settings ?? {};
  const inv = s.inventory ?? null;
  const p = inv?.permissions ?? null;
  const a = p?.audit ?? null;
  return {
    logLevel: s.log_level ?? "",
    invWrite: inv !== null,
    inventoryEnabled: inv?.enabled ?? false,
    collectorsText: (inv?.collectors ?? []).join(", "),
    invScheduleCron: inv?.schedule_cron ?? "",
    invScheduleTz: inv?.schedule_tz ?? "",
    invInheritScanPaths: inv?.inherit_scan_paths ?? false,
    invMaxEntries: inv?.max_entries || null,
    invPathsText: (inv?.paths ?? []).join("\n"),
    invPreset: inv?.preset ?? "",
    selections: (s.scan_selections ?? []).map((sel) => ({
      preset: sel.preset ?? "",
      pathsText: (sel.paths ?? []).join("\n"),
      includeText: (sel.include_regex ?? []).join("\n"),
      excludeText: (sel.exclude_regex ?? []).join("\n"),
      enabled: sel.enabled ?? true,
    })),
    selectionsEmptyStored: Array.isArray(s.scan_selections) && s.scan_selections.length === 0,
    webUI: toTri(s.web_ui_enabled),
    localAccess: toTri(s.local_access_enabled),
    authRequired: toTri(s.auth_required),
    permsConfigured: p !== null,
    permsEnabled: p?.enabled ?? PERMS_DEFAULTS.permsEnabled,
    permsResolveNames: p?.resolve_names ?? PERMS_DEFAULTS.permsResolveNames,
    permsIncludeInherited: p?.include_inherited ?? PERMS_DEFAULTS.permsIncludeInherited,
    permsIncludeEffective: p?.include_effective_access ?? PERMS_DEFAULTS.permsIncludeEffective,
    permsExcludeWellKnown: p?.exclude_well_known ?? PERMS_DEFAULTS.permsExcludeWellKnown,
    permsCollectShareAcls: p?.collect_share_acls ?? PERMS_DEFAULTS.permsCollectShareAcls,
    permsExcludePrincipalsText: (p?.exclude_principals ?? []).join(", "),
    auditConfigured: a !== null,
    auditEnabled: a?.enabled ?? PERMS_DEFAULTS.auditEnabled,
    auditRetain: a?.retain_snapshots ?? PERMS_DEFAULTS.auditRetain,
    auditAlertOnChange: a?.alert_on_change ?? PERMS_DEFAULTS.auditAlertOnChange,
    auditWatchPathsText: (a?.watch_paths ?? []).join("\n"),
  };
}

/** The create dialog's starting form. */
export function blankGroupForm(): GroupForm {
  return {
    ...settingsToForm({}),
    ...PERMS_DEFAULTS,
    // Pre-ticked for a new group: once inventory is switched on, walking what
    // the agent scans is the useful default. Alone it never writes a block
    // (see inventoryNonDefault).
    invInheritScanPaths: true,
    id: null,
    isSystem: false,
    currentVersion: 0,
    latestVersion: 0,
    memberCount: 0,
    name: "",
    description: "",
    // 100 is the server default and the band every hand-made group lands in;
    // Global sits alone at 0 so it always applies first.
    priority: 100,
    note: "",
    policyForm: blankPolicyForm(),
    policyPassthrough: {},
    storedPolicy: {},
    orig: null,
  };
}

/** The edit dialog's form, filled from one group response. */
export function groupToForm(g: ConfigGroupOut): GroupForm {
  const settings = g.settings ?? {};
  const policy = g.policy ?? {};
  const policyForm = formFromDoc(policy);
  return {
    ...settingsToForm(settings),
    id: g.id,
    isSystem: g.is_system,
    currentVersion: g.current_version,
    latestVersion: g.latest_version ?? g.current_version,
    memberCount: g.member_count,
    name: g.name,
    description: g.description ?? "",
    priority: g.priority,
    note: "",
    policyForm,
    policyPassthrough: passthroughFromDoc(policy, policyForm),
    storedPolicy: policy,
    orig: {
      name: g.name,
      description: g.description ?? "",
      priority: g.priority,
      settings,
      policy,
    },
  };
}

/** Any inventory field away from the backend default. `inherit_scan_paths`
 *  alone does not count (the create form pre-ticks it, and a block written for
 *  it alone would switch OFF a lower group's inventory), nor does a schedule
 *  zone without a cron (it is only written alongside one). */
export function inventoryNonDefault(f: SettingsFields, collectors: string[]): boolean {
  return (
    f.inventoryEnabled ||
    collectors.length > 0 ||
    f.permsConfigured ||
    !!f.invScheduleCron.trim() ||
    splitLines(f.invPathsText).length > 0 ||
    !!f.invPreset.trim() ||
    f.invMaxEntries !== null
  );
}

/** Whether buildSettings writes an `inventory` block (so its fields matter). */
export function emitsInventory(f: SettingsFields, collectors: string[]): boolean {
  return f.invWrite || inventoryNonDefault(f, collectors);
}

/** The typed settings object, omitting unset keys so the doc stays minimal
 *  (the backend rejects unknown keys — only the known ones are ever sent).
 *
 *  `collectors` comes from the checkbox editor (or, when the catalogue never
 *  loaded, the free-text field) — see ./inventoryCollectors.collectorsToSave. */
export function buildSettings(f: SettingsFields, collectors: string[]): GroupSettings {
  const settings: GroupSettings = {};
  if (f.logLevel) settings.log_level = f.logLevel as GroupSettings["log_level"];
  if (f.webUI) settings.web_ui_enabled = f.webUI === "on";
  if (f.localAccess) settings.local_access_enabled = f.localAccess === "on";
  if (f.authRequired) settings.auth_required = f.authRequired === "on";
  if (emitsInventory(f, collectors)) {
    const inventory: InventoryConfig = {
      enabled: f.inventoryEnabled,
      // Unticking every box emits `[]`, NOT a dropped key: "inventory on,
      // no collectors" is a real (and different) document from "inventory
      // never configured".
      collectors,
    };
    // Unconfigured sub-blocks are OMITTED (every optional field accepts null,
    // but "never configured" should read differently from "configured, all off").
    if (f.permsConfigured) {
      const permissions: PermissionsConfig = {
        enabled: f.permsEnabled,
        resolve_names: f.permsResolveNames,
        include_inherited: f.permsIncludeInherited,
        include_effective_access: f.permsIncludeEffective,
        exclude_well_known: f.permsExcludeWellKnown,
        collect_share_acls: f.permsCollectShareAcls,
      };
      const principals = splitTags(f.permsExcludePrincipalsText);
      if (principals.length) permissions.exclude_principals = principals;
      if (f.auditConfigured) {
        const audit: AuditConfig = {
          enabled: f.auditEnabled,
          retain_snapshots: f.auditRetain,
          alert_on_change: f.auditAlertOnChange,
        };
        const watch = splitLines(f.auditWatchPathsText);
        if (watch.length) audit.watch_paths = watch;
        permissions.audit = audit;
      }
      inventory.permissions = permissions;
    }
    // Central-side scheduling — the worker tick enqueues the same inventory
    // command an operator fires by hand.
    if (f.invScheduleCron.trim()) {
      inventory.schedule_cron = f.invScheduleCron.trim();
      // The tz only means anything alongside a cron (the backend 422s a
      // dangling one), and "" = UTC = the key omitted.
      if (f.invScheduleTz) inventory.schedule_tz = f.invScheduleTz;
    }
    const invPaths = splitLines(f.invPathsText);
    if (invPaths.length) inventory.paths = invPaths;
    if (f.invPreset.trim()) inventory.preset = f.invPreset.trim();
    if (f.invInheritScanPaths) inventory.inherit_scan_paths = true;
    const maxEntries = intOrNull(f.invMaxEntries, INV_MAX_ENTRIES);
    if (maxEntries !== null) inventory.max_entries = maxEntries;
    settings.inventory = inventory;
  }
  if (f.selections.length) {
    settings.scan_selections = f.selections.map((r): ScanSelection => {
      const sel: ScanSelection = { enabled: r.enabled };
      if (r.preset) sel.preset = r.preset;
      const paths = splitLines(r.pathsText);
      if (paths.length) sel.paths = paths;
      const inc = splitLines(r.includeText);
      if (inc.length) sel.include_regex = inc;
      const exc = splitLines(r.excludeText);
      if (exc.length) sel.exclude_regex = exc;
      return sel;
    });
  } else if (f.selectionsEmptyStored) {
    settings.scan_selections = [];
  }
  return settings;
}

/** Canonical JSON: object keys sorted, null/undefined-valued keys dropped
 *  (absent and null mean the same thing in both sections). Array order and
 *  empty arrays are kept — `collectors: []` is a real value. */
function canonical(v: unknown): unknown {
  if (Array.isArray(v)) return v.map(canonical);
  if (v && typeof v === "object") {
    const out: Record<string, unknown> = {};
    for (const k of Object.keys(v).sort()) {
      const x = (v as Record<string, unknown>)[k];
      if (x !== null && x !== undefined) out[k] = canonical(x);
    }
    return out;
  }
  return v;
}

/** Whether two documents mean the same thing (see canonical). */
export function sameDoc(a: unknown, b: unknown): boolean {
  return JSON.stringify(canonical(a ?? {})) === JSON.stringify(canonical(b ?? {}));
}

export type SaveOptions = {
  collectors: string[];
  mode: "now" | "rollout";
  tiers?: RolloutTier[];
  /** ISO string (already converted to UTC) or null = central's next tick. */
  startsAt?: string | null;
  /** Cancel a live rollout in the same transaction (after the operator said so). */
  supersede?: boolean;
};

export type SaveBody =
  | { kind: "create"; body: ConfigGroupIn }
  | {
      kind: "update";
      body: ConfigGroupUpdateIn;
      /** True when the body carries the document, i.e. a new version is published. */
      publishes: boolean;
    };

/** The request the dialog sends. */
export function groupSaveBody(f: GroupForm, opts: SaveOptions): SaveBody {
  // The checkbox list follows the catalogue's order, not the stored one: the
  // same SET keeps the stored order, so re-ordering alone is never a publish.
  const storedCols = f.orig?.settings?.inventory?.collectors ?? null;
  const sameSet =
    storedCols !== null &&
    storedCols.length === opts.collectors.length &&
    opts.collectors.every((c) => storedCols.includes(c));
  const settings = buildSettings(f, sameSet ? [...storedCols] : opts.collectors);
  const policy = buildPolicyDoc(f.policyForm, f.policyPassthrough);
  const name = f.name.trim();
  const description = f.description.trim();
  if (f.id === null || f.orig === null) {
    return {
      kind: "create",
      body: { name, description: description || null, priority: f.priority, settings, policy },
    };
  }
  const o = f.orig;
  // "Changed" is judged against the STORED document rebuilt through this same
  // form, not the stored JSON itself: a document written elsewhere (no
  // `enabled` on a selection, `paths: []`, a partial permissions block…) comes
  // back in the form's shape even when nothing was touched, and treating that
  // as an edit would publish — and during a live rollout offer to cancel it —
  // over a description change. An unchanged save sends no document, so the
  // stored one stays verbatim.
  const baseForm = settingsToForm(o.settings);
  const baseSettings = buildSettings(baseForm, o.settings?.inventory?.collectors ?? []);
  const basePolicyForm = formFromDoc(o.policy);
  const basePolicy = buildPolicyDoc(basePolicyForm, passthroughFromDoc(o.policy, basePolicyForm));
  const body: ConfigGroupUpdateIn = {};
  if (f.latestVersion >= 1) body.if_version = f.latestVersion;
  // An explicit null clears it; absent keeps it.
  if (description !== o.description.trim()) body.description = description || null;
  // Global's name and priority are fixed (409 if sent at all, even unchanged).
  // Elsewhere only a CHANGE is sent, so an unrelated save can never undo a
  // reorder someone made while this dialog was open.
  if (!f.isSystem) {
    if (name !== o.name) body.name = name;
    if (f.priority !== o.priority) body.priority = f.priority;
  }
  const publishes =
    opts.mode === "rollout" || !sameDoc(settings, baseSettings) || !sameDoc(policy, basePolicy);
  if (publishes) {
    body.settings = settings;
    body.policy = policy;
    if (f.note.trim()) body.note = f.note.trim();
    if (opts.mode === "rollout") body.rollout = { tiers: opts.tiers ?? [], starts_at: opts.startsAt ?? null };
    if (opts.supersede) body.supersede_rollout = true;
  }
  return { kind: "update", body, publishes };
}

export type GroupConflict =
  | { kind: "version"; latest: number | null }
  | { kind: "rollout"; targetVersion: number | null; status: string };

/** The 409s the dialog offers a way out of: someone else published since the
 *  editor was filled (reload), or a rollout is live (cancel it and publish). */
export function groupConflict(e: unknown): GroupConflict | null {
  if (!(e instanceof ApiError) || e.status !== 409) return null;
  const code = errorCode(e);
  const d = e.detail as Record<string, unknown>;
  const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
  if (code === "version_conflict")
    return { kind: "version", latest: num(d.latest_version) ?? num(d.current_version) };
  if (code === "rollout_active")
    return {
      kind: "rollout",
      targetVersion: num(d.target_version),
      status: typeof d.rollout_status === "string" ? d.rollout_status : "running",
    };
  return null;
}

/** The complete non-system id list with `id` moved one place (`dir` -1 =
 *  merges earlier), or null when it cannot move. Global is never in it. */
export function reorderedIds(
  groups: readonly Pick<ConfigGroupOut, "id" | "is_system">[],
  id: string,
  dir: -1 | 1,
): string[] | null {
  const ids = groups.filter((g) => !g.is_system).map((g) => g.id);
  const i = ids.indexOf(id);
  const j = i + dir;
  if (i < 0 || j < 0 || j >= ids.length) return null;
  [ids[i], ids[j]] = [ids[j], ids[i]];
  return ids;
}
