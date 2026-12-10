// Exclusion-preset editor limits, mirroring backend/filearr/api/presets.py:
// at most 500 patterns (PresetIn/PresetPatchIn/ForkIn max_length) and 512
// characters per pattern (_clean_patterns). Blank lines and `#` comments are
// dropped server-side too, so they do not count. DOM-free, Node-tested.

export const MAX_PATTERNS = 500;
export const MAX_PATTERN_LENGTH = 512;

export interface PatternCheck {
  patterns: string[];
  /** Field-level problems; Save is blocked while any exist. */
  errors: string[];
}

export function checkPatterns(text: string): PatternCheck {
  const patterns = text.split("\n").map((l) => l.trim()).filter((l) => l && !l.startsWith("#"));
  const errors: string[] = [];
  if (patterns.length > MAX_PATTERNS) {
    errors.push(`A preset holds at most ${MAX_PATTERNS} patterns (${patterns.length} entered).`);
  }
  const long = patterns.map((p, i) => ({ n: i + 1, len: p.length })).filter((x) => x.len > MAX_PATTERN_LENGTH);
  if (long.length) {
    const first = long[0];
    errors.push(
      `Pattern ${first.n} is ${first.len} characters; the limit is ${MAX_PATTERN_LENGTH}` +
        (long.length > 1 ? ` (and ${long.length - 1} more over the limit).` : "."),
    );
  }
  return { patterns, errors };
}
