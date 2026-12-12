// A37 — the Search size slider on a log scale. File sizes have a long tail
// (bytes to hundreds of GB), so a linear 0..max track spends nearly all of its
// width on the largest few files. The slider moves in positions
// 0..SLIDER_STEPS; these map to bytes logarithmically between the facet bounds.
// The search still gets exact byte bounds: both ends are the bounds themselves
// (so a full-range slider stays a no-op), and every value in between is whole
// bytes rounded to the unit fmtBytes shows (one decimal), so the chip and the
// filter agree. Pure and DOM-free (tests/logScale.node.test.ts).

export const SLIDER_STEPS = 1000;

const UNIT = 1024;

/** Whole bytes, rounded to one decimal of the unit fmtBytes would show. */
export function roundToUnit(bytes: number): number {
  if (!Number.isFinite(bytes) || bytes <= 0) return 0;
  if (bytes < UNIT) return Math.round(bytes);
  let scale = 1;
  while (bytes / scale >= UNIT) scale *= UNIT;
  return Math.round((Math.round((bytes / scale) * 10) / 10) * scale);
}

// The log domain: min is floored to 1 byte (log 0 is undefined).
function domain(min: number, max: number): { lo: number; span: number } {
  const lo = Math.log(Math.max(1, min));
  const hi = Math.log(Math.max(1, max));
  return { lo, span: Math.max(0, hi - lo) };
}

/** Bytes → slider position (0..SLIDER_STEPS, integer, monotonic). */
export function toSlider(bytes: number, min: number, max: number): number {
  if (!(max > min) || !(bytes > min)) return 0;
  if (bytes >= max) return SLIDER_STEPS;
  const { lo, span } = domain(min, max);
  if (span === 0) return 0;
  const p = Math.round(((Math.log(Math.max(1, bytes)) - lo) / span) * SLIDER_STEPS);
  // Strictly inside the bounds stays strictly inside the track, so only the
  // bounds themselves sit on the ends (where fromSlider is exact).
  return Math.min(SLIDER_STEPS - 1, Math.max(1, p));
}

/** Slider position → bytes in [min, max]: the ends exact, the rest rounded to
 *  the displayed unit. Monotonic in `pos`. */
export function fromSlider(pos: number, min: number, max: number): number {
  if (!(max > min) || !(pos > 0)) return min;
  if (pos >= SLIDER_STEPS) return max;
  const { lo, span } = domain(min, max);
  const v = roundToUnit(Math.exp(lo + (pos / SLIDER_STEPS) * span));
  return Math.min(max, Math.max(min, v));
}
