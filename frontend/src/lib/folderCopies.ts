// The wording of "Is this folder kept elsewhere too?". It must never sound safer
// than what was compared.
import type { FolderCopies } from "./api";
import { fmtBytes } from "./format.ts";

const files = (n: number) => `${n.toLocaleString("en-US")} ${n === 1 ? "file" : "files"}`;

export function copiesHeadline(c: FolderCopies): string {
  const compared = c.files - c.not_compared;
  if (compared === 0) return "There is nothing to compare in this folder";
  if (c.only_here === 0) {
    return compared === 1 ? "The one compared file also exists elsewhere"
      : `All ${files(compared)} that could be compared also exist elsewhere`;
  }
  if (c.copied === 0) return `No copies elsewhere: ${files(c.only_here)} (${fmtBytes(c.only_here_bytes)}) only here`;
  return `${files(c.only_here)} (${fmtBytes(c.only_here_bytes)}) of ${compared.toLocaleString("en-US")} ${c.only_here === 1 ? "is" : "are"} only here`;
}

export function copiesNotes(c: FolderCopies): string[] {
  const out: string[] = [];
  if (c.not_compared) {
    out.push(`${files(c.not_compared)} could not be compared (no checksum: for example .nfo files, posters and links). Check them yourself.`);
  }
  if (c.copied_by_samples) {
    out.push(`${files(c.copied_by_samples)} ${c.copied_by_samples === 1 ? "was" : "were"} compared by samples, not in full.`);
  }
  if (c.files) out.push("Files that Filearr leaves out of its scans, and empty files, are not counted.");
  return out;
}
