// DOM-free helpers for the kit Skeleton and the `reserve` prop of StateBlock
// and DataTable (P9 ruling 11, CLS budget 0.1). Kept out of the components so
// Node tests cover them.

/** How a loading box holds the height of the content that replaces it: a px
 *  number becomes an inline `min-height`; a string is Tailwind min-height
 *  classes, responsive variants included ("min-h-72 lg:min-h-48"). Write the
 *  classes literally at the call site so Tailwind generates them. Tokens that
 *  are not min-heights are dropped: `reserve` sizes the box, it never styles
 *  it. Nothing to reserve → no style, empty class. */
export function reserveAttrs(reserve: number | string | undefined): { style: string | undefined; class: string } {
  if (typeof reserve === "number") {
    return Number.isFinite(reserve) && reserve > 0 ? { style: `min-height: ${reserve}px`, class: "" } : { style: undefined, class: "" };
  }
  const cls = (reserve ?? "")
    .split(/\s+/)
    .filter((t) => /^(?:[a-z0-9-]+:)*min-h-[\w./[\]()-]+$/.test(t))
    .join(" ");
  return { style: undefined, class: cls };
}

/** Width class per placeholder line: full lines with a shorter last one, the
 *  shape of a paragraph. Always at least one line. */
export function skeletonLineWidths(lines: number): string[] {
  const n = Math.max(1, Math.floor(lines));
  return Array.from({ length: n }, (_, i) => (n > 1 && i === n - 1 ? "w-2/3" : "w-full"));
}
