// What a Jobs refresh loads (P9 ruling 5). The page header reads the jobs
// summary on every sub, so every refresh fetches it; the plain 4 s poll adds
// only the parts the visible sub renders, and a forced refresh (after an
// action) fetches every part, as the single-page refresh always did.
// DOM-free, so it is Node-tested.

import type { JobsSub } from "./routes";

/** Load order inside one refresh (summary first: the others never run when
 *  it fails). */
export type JobsPart = "summary" | "failures" | "maint" | "backups";
export const ALL_PARTS: readonly JobsPart[] = ["summary", "failures", "maint", "backups"];

const SUB_PARTS: Record<JobsSub, readonly JobsPart[]> = {
  queues: ["failures"],
  maintenance: ["maint"],
  // The backup button's busy state and the tracked backup job settle from
  // the maintenance registry (backup_now's last run), so it is polled too.
  backups: ["maint", "backups"],
  // Features, updates and logs panels load themselves.
  system: [],
};

/** The parts the sub `sub` renders, beyond the summary. */
export function partsForSub(sub: JobsSub | null): readonly JobsPart[] {
  return sub ? SUB_PARTS[sub] : [];
}

/** "poll" = the plain tick (and the Refresh button); "full" = a forced refresh. */
export type RefreshKind = "poll" | "full";

/** The parts one refresh loads, in ALL_PARTS order. */
export function refreshParts(kind: RefreshKind, sub: JobsSub | null): ReadonlySet<JobsPart> {
  if (kind === "full") return new Set(ALL_PARTS);
  const want = new Set<JobsPart>(["summary", ...partsForSub(sub)]);
  return new Set(ALL_PARTS.filter((p) => want.has(p)));
}

type Instant = string | number;

/** Seconds from `start` to `end` (or to `now` while running), clamped at 0;
 *  null when either timestamp does not parse. Always recomputed from the
 *  timestamps, so a display that paused while the tab was hidden is right
 *  again on its first tick back. */
export function elapsedSecs(start: Instant, end: Instant | null | undefined, now: number): number | null {
  const t0 = typeof start === "number" ? start : Date.parse(start);
  const t1 = end == null ? now : typeof end === "number" ? end : Date.parse(end);
  if (Number.isNaN(t0) || Number.isNaN(t1)) return null;
  return Math.max((t1 - t0) / 1000, 0);
}
