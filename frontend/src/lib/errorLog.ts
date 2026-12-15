// The last few errors this tab ran into, for "Copy as Markdown" on the About page:
// a bug report otherwise arrives without the one line that explains it. Memory only,
// never sent anywhere. DOM-free apart from watchErrors().

export interface LoggedError {
  at: string;
  where: string;
  message: string;
}

const MAX = 20;
const entries: LoggedError[] = [];

export function describeError(e: unknown): string {
  const text = e instanceof Error ? `${e.name}: ${e.message}` : String(e);
  return text.length > 500 ? `${text.slice(0, 500)}…` : text;
}

export function logError(where: string, e: unknown, now = new Date()): void {
  entries.push({ at: now.toISOString(), where, message: describeError(e) });
  if (entries.length > MAX) entries.shift();
}

/** Oldest first. */
export const loggedErrors = (): readonly LoggedError[] => entries;

/** Record uncaught errors and rejections, tagged with the page they happened on. */
export function watchErrors(): void {
  // Only the route: what follows "?" in the hash is the person's search.
  const page = () => location.hash.split("?")[0] || "#/";
  window.addEventListener("error", (e) => logError(page(), e.error ?? e.message));
  window.addEventListener("unhandledrejection", (e) => logError(page(), e.reason));
}
