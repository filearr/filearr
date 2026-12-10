// Audit feed filters. The keyset cursor is only valid for the filter set it was
// issued under, so the panel keeps an APPLIED snapshot and keys the cursor to it;
// editing the inputs changes nothing until Apply. DOM-free.

export type AuditFilters = { event_type?: string; since?: string; until?: string };
export type AuditCursor = { key: string; value: string };

/** Canonical key of a filter set (empty values are absent). */
export function filtersKey(f: AuditFilters): string {
  return JSON.stringify([f.event_type || "", f.since || "", f.until || ""]);
}

/** Request params for the applied filters; the cursor rides along only if it
 *  was issued for exactly this filter set. */
export function auditQuery(
  applied: AuditFilters,
  cursor: AuditCursor | null,
): AuditFilters & { cursor?: string } {
  const out: AuditFilters & { cursor?: string } = {
    event_type: applied.event_type || undefined,
    since: applied.since || undefined,
    until: applied.until || undefined,
  };
  if (cursor && cursor.key === filtersKey(applied)) out.cursor = cursor.value;
  return out;
}

export function isoOrEmpty(v: string): string | undefined {
  if (!v) return undefined;
  const d = new Date(v);
  return isNaN(d.getTime()) ? undefined : d.toISOString();
}

/** Select options (without the leading "all"): the served vocabulary, plus the
 *  current filter value if the vocabulary lacks it, so the select never lies. */
export function eventTypeOptions(vocab: string[], current: string): string[] {
  return current && !vocab.includes(current) ? [current, ...vocab] : vocab;
}
