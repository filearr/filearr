// Pages of "Recently added" put together. A page covers a number of files, so a
// folder can go on in the next one: its two halves become one line.
export type ArrivalLine = {
  day: string;
  library_id: string;
  folder: string;
  files: number;
  bytes: number;
};

const same = (a: ArrivalLine, b: ArrivalLine) =>
  a.day === b.day && a.library_id === b.library_id && a.folder === b.folder;

export function mergeArrivals<T extends ArrivalLine>(have: T[], more: T[]): T[] {
  const out = have.map((g) => ({ ...g }));
  for (const g of more) {
    const old = out.find((x) => same(x, g));
    if (old) {
      old.files += g.files;
      old.bytes += g.bytes;
    } else out.push({ ...g });
  }
  return out;
}

export function byDay<T extends ArrivalLine>(groups: T[]): { day: string; files: number; bytes: number; groups: T[] }[] {
  const days = new Map<string, T[]>();
  for (const g of groups) days.set(g.day, [...(days.get(g.day) ?? []), g]);
  return [...days].sort(([a], [b]) => (a < b ? 1 : -1)).map(([day, gs]) => ({
    day,
    files: gs.reduce((n, g) => n + g.files, 0),
    bytes: gs.reduce((n, g) => n + g.bytes, 0),
    groups: gs,
  }));
}
