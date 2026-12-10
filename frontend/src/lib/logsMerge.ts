// Logs auto-refresh: merge page one into what is already loaded instead of
// replacing it, so "Load older" pages survive the 10 s tick. DOM-free.

type WithId = { id: number };

/** Merge a freshly fetched newest page into the loaded rows (newest first).
 *  - overlap (fresh shares an id with what we hold, or we hold nothing): new
 *    rows go on top, the older pages and their cursor stay;
 *  - gap (every fresh row is newer than all we hold: more arrived than a page):
 *    prepending would hide the gap, so fresh replaces and its cursor is used;
 *  - empty fresh page: the filters match nothing; clear. */
export function mergeLogRefresh<T extends WithId>(
  existing: T[],
  existingCursor: number | null,
  fresh: T[],
  freshCursor: number | null,
): { rows: T[]; cursor: number | null } {
  const dedup = (rows: T[]) => {
    const seen = new Set<number>();
    return rows.filter((r) => (seen.has(r.id) ? false : (seen.add(r.id), true)));
  };
  if (fresh.length === 0) return { rows: [], cursor: null };
  if (existing.length === 0) return { rows: dedup(fresh), cursor: freshCursor };
  const held = new Set(existing.map((r) => r.id));
  const overlaps = fresh.some((r) => held.has(r.id));
  if (!overlaps) return { rows: dedup(fresh), cursor: freshCursor };
  const newer = fresh.filter((r) => !held.has(r.id));
  return { rows: dedup([...newer, ...existing]), cursor: existingCursor };
}
