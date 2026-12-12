// Theme resolution, DOM-free so it runs under Node's test runner.
// theme.svelte.ts paints the result; App and the account page pick the mode.

export type Mode = "light" | "dark" | "system";
export type Resolved = "light" | "dark";
export const MODES: readonly Mode[] = ["light", "dark", "system"];

export function isMode(x: unknown): x is Mode {
  return typeof x === "string" && (MODES as readonly string[]).includes(x);
}

/** The theme actually painted: an explicit mode wins; "system" follows the OS. */
export function resolveTheme(mode: Mode, osDark: boolean): Resolved {
  return mode === "system" ? (osDark ? "dark" : "light") : mode;
}

/** `<meta name="theme-color">` per painted theme: that theme's `--surface`
 *  (app.css; a Node test keeps the two in step), so the browser chrome on
 *  phones runs into the page instead of framing it. */
export const THEME_COLOR: Readonly<Record<Resolved, string>> = { light: "#ffffff", dark: "#020617" };

export function themeColor(resolved: Resolved): string {
  return THEME_COLOR[resolved];
}
