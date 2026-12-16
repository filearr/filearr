// The last few errors this tab ran into, for "Copy as Markdown" on the About page:
// a bug report otherwise arrives without the one line that explains it. Memory only,
// never sent anywhere, and redacted, because such a report is often public. DOM-free apart from watchErrors().

import { redact } from "./redact.ts";

export interface LoggedError {
  at: string;
  where: string;
  message: string;
}

const MAX = 20;
const entries: LoggedError[] = [];

export function describeError(e: unknown): string {
  // An object that is no error may be a server answer: name its type only.
  const raw = e instanceof Error ? `${e.name}: ${e.message}`
    : typeof e === "object" && e !== null ? "an object was thrown" : String(e);
  // Cut long before the limit matters, so a huge message stays cheap to redact.
  const text = redact(raw.slice(0, 2000));
  return text.length > 500 ? `${text.slice(0, 500)}…` : text;
}

export function logError(where: string, e: unknown, now = new Date()): void {
  entries.push({ at: now.toISOString(), where: redact(where), message: describeError(e) });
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
