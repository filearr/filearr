// Several values in one flat parameter (the search deep link, saved searches):
// comma-joined, with a comma or backslash inside a value escaped by a backslash.
// Directory names are commonly "Doe, John", which a plain join cut in two.

export function joinList(values: readonly string[]): string {
  return values.map((v) => v.replace(/[\\,]/g, "\\$&")).join(",");
}

/** Inverse of joinList. A plain comma-joined list (older links) reads as before;
 *  a backslash only escapes a comma or another backslash, so `DOMAIN\user` from
 *  such a link survives too. */
export function splitList(joined: string | null | undefined): string[] {
  const out: string[] = [];
  let cur = "";
  const s = joined ?? "";
  for (let i = 0; i < s.length; i++) {
    if (s[i] === "\\" && (s[i + 1] === "," || s[i + 1] === "\\")) cur += s[++i];
    else if (s[i] === ",") {
      out.push(cur);
      cur = "";
    } else cur += s[i];
  }
  out.push(cur);
  return out.map((v) => v.trim()).filter(Boolean);
}
