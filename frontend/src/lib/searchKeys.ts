// Search page keyboard map, as a pure function so the target gate is testable.
// The page listens on window, so every key typed anywhere on it lands here:
// list keys must only fire from the results listbox (or the bare page), never
// from the facet inputs, selects or buttons (A1). The query box is the
// combobox for the results: plain ArrowDown/ArrowUp there move the results
// cursor, every other key (Enter, Space, letters) stays with the text box.

export type KeyAction =
  | "focusSearch"
  | "move:-1"
  | "move:1"
  | "move:left"
  | "move:right"
  | "open"
  | "copy"
  | "toggle";

const CONTROLS = new Set(["INPUT", "SELECT", "TEXTAREA", "BUTTON", "A"]);

export function listKeyAction(
  e: { key: string; metaKey: boolean; ctrlKey: boolean; shiftKey: boolean },
  target: { tag: string; editable: boolean; inListbox: boolean; combobox: boolean },
  state: { modalOpen: boolean; view: string; hasHits: boolean },
): KeyAction | null {
  const mod = e.metaKey || e.ctrlKey;
  // Cmd/Ctrl+K works from anywhere; '/' only when not typing.
  if (mod && (e.key === "k" || e.key === "K")) return "focusSearch";
  if (e.key === "/" && !target.editable) return "focusSearch";

  // The ItemDetail modal owns keys while open; on the map, arrows pan.
  if (state.modalOpen || state.view === "map" || !state.hasHits) return null;
  if (target.combobox && !mod && !e.shiftKey) {
    if (e.key === "ArrowDown") return "move:1";
    if (e.key === "ArrowUp") return "move:-1";
  }
  if (target.editable) return null;
  if (!target.inListbox && CONTROLS.has(target.tag)) return null;

  const bare = target.tag === "BODY" || target.tag === "MAIN";
  if (e.key === "ArrowDown") return target.inListbox || bare ? "move:1" : null;
  if (e.key === "ArrowUp") return target.inListbox || bare ? "move:-1" : null;
  // A35: the thumbnail grid also steps sideways (Up/Down move a whole row).
  if (state.view === "grid" && !mod && !e.shiftKey && (target.inListbox || bare)) {
    if (e.key === "ArrowLeft") return "move:left";
    if (e.key === "ArrowRight") return "move:right";
  }
  if (!target.inListbox) return null;
  if (e.key === "Enter") return mod ? "copy" : "open";
  if (e.key === " ") return "toggle";
  return null;
}

/** Number of column tracks in a computed `grid-template-columns` value
 *  ("200px 200px 200px" → 3). Line names (`[a]`) are skipped; anything
 *  unreadable counts as one column. */
export function columnCount(template: string): number {
  const tracks = (template ?? "")
    .replace(/\[[^\]]*\]/g, " ")
    .trim()
    .split(/\s+/)
    .filter((t) => t && t !== "none");
  return Math.max(1, tracks.length);
}

export type GridKey = "ArrowUp" | "ArrowDown" | "ArrowLeft" | "ArrowRight";

/** A35: the next cursor index in a grid of `count` tiles laid out `cols` per
 *  row. Up/Down move one row (Up on the first row stays put; Down into a
 *  shorter last row lands on its last tile, Down on the last row stays put);
 *  Left/Right step one tile and clamp at the ends. */
export function gridMove(index: number, key: GridKey, cols: number, count: number): number {
  if (count <= 0) return 0;
  const c = Math.max(1, Math.floor(cols) || 1);
  const i = Math.min(count - 1, Math.max(0, index));
  switch (key) {
    case "ArrowLeft":
      return Math.max(0, i - 1);
    case "ArrowRight":
      return Math.min(count - 1, i + 1);
    case "ArrowUp":
      return i - c >= 0 ? i - c : i;
    case "ArrowDown": {
      if (i + c < count) return i + c;
      const lastRow = Math.floor((count - 1) / c);
      return Math.floor(i / c) < lastRow ? count - 1 : i;
    }
  }
}
