// Client error capture (P10 ruling 11) — the cheap half that lives in the
// entry chunk. It only remembers WHAT was thrown, WHERE (route) and WHEN, for
// the last few distinct errors; turning that into redacted text is
// ./errorLog's job, which only About's chunk loads. (Doing it here measured
// +6.8 % on the entry chunk; the P10 cap is 5 %.)
//
// DOM-free so it runs under Node (tests/errorLog.node.test.ts); the window,
// clock and location are injected. Fed by:
//   * the page outlet's <svelte:boundary> onerror (kind "render") — errors
//     while a page renders or runs its effects;
//   * window "error" / "unhandledrejection" (kinds "error" / "rejection") —
//     what a boundary never sees: event handlers, timers, promise callbacks;
//   * window "vite:preloadError" (kind "preload") — a lazy chunk that would
//     not load (the reload itself is ./preloadGuard's job).

import { routeFromHash } from "./routes.ts";

export type ErrorKind = "error" | "rejection" | "render" | "preload";

/** One captured occurrence (or a run of identical ones). `reason` is the raw
 *  thrown value: it never leaves the tab except through ./errorLog's
 *  redaction. */
export type CapturedError = { at: number; route: string; kind: ErrorKind; reason: unknown; count: number };

export const ERROR_LOG_SIZE = 20;

/** The route an error happened on, as the app resolved it (./routes
 *  routeFromHash): `#/<page>[/<sub>]`, so a hash's query (search terms,
 *  filters) or an unknown first segment (anything typed after `#/`) is never
 *  logged; a browse route keeps its library id and drops the folder path — a
 *  real file path. */
export function routeOf(loc: { pathname: string; hash: string }): string {
  const r = routeFromHash(loc.hash);
  const hash =
    r.page === "browse"
      ? `#/browse/${encodeURIComponent(r.browseLib)}/${r.browsePath ? "…" : ""}`
      : `#/${r.page}${r.sub ? `/${r.sub}` : ""}`;
  return loc.pathname + hash;
}

/** Same thrown value as far as the log can tell: identical Errors (name,
 *  message, stack) or identical primitives. Objects other than Errors are
 *  compared by type only, which is all ./errorLog keeps of them. */
function sameReason(a: unknown, b: unknown): boolean {
  if (a instanceof Error && b instanceof Error)
    return a.name === b.name && a.message === b.message && a.stack === b.stack;
  if (typeof a === "object" && a !== null && !(a instanceof Error)) return typeof b === "object" && b !== null && !(b instanceof Error);
  return a === b;
}

export type ErrorCapture = {
  record(kind: ErrorKind, reason: unknown): void;
  /** Oldest first; a copy. */
  captured(): CapturedError[];
  clear(): void;
};

export function createErrorCapture(deps: { now?: () => number; route?: () => string } = {}): ErrorCapture {
  const now = deps.now ?? Date.now;
  const route = deps.route ?? (() => routeOf(location));
  let buf: CapturedError[] = [];
  return {
    record(kind, reason) {
      let where = "unknown";
      try {
        where = route();
      } catch {
        /* no location (tests, workers): keep "unknown" */
      }
      const at = now();
      const last = buf.at(-1);
      // A render loop must not push every earlier error out of the log.
      if (last && last.kind === kind && last.route === where && sameReason(last.reason, reason)) {
        buf = [...buf.slice(0, -1), { ...last, at, count: last.count + 1 }];
      } else {
        buf = [...buf, { at, route: where, kind, reason, count: 1 }].slice(-ERROR_LOG_SIZE);
      }
    },
    captured: () => [...buf],
    clear() {
      buf = [];
    },
  };
}

/** The tab's one log: main.ts and the page boundary feed it, About reads it. */
export const errorCapture = createErrorCapture();

type Listener = (e: unknown) => void;
type Target = {
  addEventListener(type: string, fn: Listener): void;
  removeEventListener(type: string, fn: Listener): void;
};

/** Feed window errors, unhandled rejections and chunk-load failures into
 *  `log`. Returns the uninstaller. A resource that failed to load (an <img>,
 *  a <script>) carries neither an error nor a message and is not recorded: it
 *  does not reach a bubbling window listener anyway, and thumbnails have their
 *  own fallback. */
export function installErrorCapture(win: Target, log: ErrorCapture): () => void {
  const pairs: [string, Listener][] = [
    [
      "error",
      (e) => {
        const ev = e as { error?: unknown; message?: unknown };
        if (ev.error != null) log.record("error", ev.error);
        else if (typeof ev.message === "string" && ev.message) log.record("error", ev.message);
      },
    ],
    ["unhandledrejection", (e) => log.record("rejection", (e as { reason?: unknown }).reason)],
    ["vite:preloadError", (e) => log.record("preload", (e as { payload?: unknown }).payload)],
  ];
  for (const [t, fn] of pairs) win.addEventListener(t, fn);
  return () => {
    for (const [t, fn] of pairs) win.removeEventListener(t, fn);
  };
}
