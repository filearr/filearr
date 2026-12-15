/** One key per row, unique even when `rowKey` repeats itself: Svelte throws on a
 *  duplicate, so a server (or an agent) reporting the same thing twice would take
 *  the whole table down. The first of them keeps its own key. */
export function rowKeys<T>(rows: readonly T[], rowKey: (row: T) => string | number): (string | number)[] {
  const seen = new Map<string | number, number>();
  return rows.map((row) => {
    const key = rowKey(row);
    const n = seen.get(key) ?? 0;
    seen.set(key, n + 1);
    return n === 0 ? key : `${key}#${n}`;
  });
}
