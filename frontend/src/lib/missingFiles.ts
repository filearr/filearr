// The words of the "Missing files" panel. DOM-free, Node-tested.
import { fmtBytes, fmtDate } from "./format.ts";

export type MissingCounts = {
  files: number;
  bytes: number;
  recent: number;
  copied: number | null;
  edited: number;
  missing_since: string | null;
  keep_days: number;
};

const n = (v: number, one: string, many: string) => `${v.toLocaleString("en-US")} ${v === 1 ? one : many}`;

export function missingHeadline(m: MissingCounts): string {
  if (m.files) return `The scan no longer finds ${n(m.files, "file", "files")} (${fmtBytes(m.bytes)}).`;
  return m.recent ? "No file has been missing for a day yet." : "No files are missing here.";
}

export function missingNotes(m: MissingCounts): string[] {
  const out: string[] = [];
  if (m.recent) {
    out.push(`${n(m.recent, "file was", "files were")} found missing less than a day ago. You can remove ${m.recent === 1 ? "it" : "them"} tomorrow; until then, check that the disk is there.`);
  }
  if (!m.files) return out;
  out.unshift("They were deleted or moved, or a filter of the library leaves them out now.");
  const without = m.files - (m.copied ?? 0);
  if (m.copied === null) {
    // Not compared: the numbers would include the recent ones.
  } else if (!without) out.push("All of them still exist somewhere else, with the same contents.");
  else if (m.copied) out.push(`${n(m.copied, "still exists", "still exist")} somewhere else with the same contents, ${n(without, "does", "do")} not.`);
  else out.push("No copy with the same contents was found in the catalog.");
  if (m.missing_since) out.push(`The first one was found missing around ${fmtDate(m.missing_since)}.`);
  return out;
}

/** What the person agrees to. */
export function removalDetails(m: MissingCounts): string[] {
  const out = [
    "Only the entries in the catalog go. Nothing on the disk is touched",
    `You can undo it for ${n(m.keep_days, "day", "days")}. After that they are deleted for good`,
    "A file that turns up again in the same place during that time comes back with its tags",
  ];
  if (m.edited) out.push(`${n(m.edited, "file has", "files have")} tags or details you added. These go too`);
  return out;
}
