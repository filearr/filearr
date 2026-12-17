// Pure helpers of ImportConnectionsPanel. DOM-free.
import type { ImportMapping } from "./api.ts";

/** "/tv → media / TV": what a suggested mapping does. */
export function mappingLabel(m: ImportMapping, libraryName: (id: string) => string): string {
  return `${m.path} → ${libraryName(m.library_id)}${m.folder ? ` / ${m.folder}` : ""}`;
}

/** `list` with `m` in it; a row for the same folder is replaced, not doubled. */
export function withMapping(list: ImportMapping[], m: ImportMapping): ImportMapping[] {
  return [...list.filter((x) => x.path !== m.path), m];
}
