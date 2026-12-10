// Wording for the taxonomy maintenance confirms (P8 M16). DOM-free.

export interface SeedPreview {
  added_count: number;
  added: Record<string, string[]>;
  skipped?: unknown[];
}

/** Body of the confirm() shown before the real "Sync built-in seed". null when
 *  the dry run found nothing to adopt (no confirm needed). */
export function seedPreviewMessage(r: SeedPreview): string | null {
  if (!r.added_count) return null;
  const groups = Object.keys(r.added).length;
  const kept = r.skipped?.length ?? 0;
  return (
    `Adopt ${r.added_count} new extension${r.added_count === 1 ? "" : "s"} across ` +
    `${groups} group${groups === 1 ? "" : "s"}.` +
    (kept ? ` ${kept} stay where you placed them.` : "") +
    " Existing placements are never overridden."
  );
}

export const RECLASSIFY_CONFIRM =
  "Recompute the category and group of EVERY active item in the catalogue from the current taxonomy and re-sync " +
  "the changed search documents. No rescan, but on a large catalogue this takes a while.";

export const TAXONOMY_CHANGED_NOTICE =
  "Taxonomy changed — reclassify items to apply it to existing files.";
