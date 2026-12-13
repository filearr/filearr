// Client error log (P10 ruling 11) — the redacted, bounded text About's
// "Copy as Markdown" appends. Built on demand from ./errorCapture's raw
// buffer, so this module stays out of the entry chunk (only About loads it).
//
// The output is pasted into public bug reports, so each entry is deliberately
// thin: the time, the route without its query (./errorCapture.routeOf), the
// message, and the first few stack frames — every line with URL query strings
// and token-like values removed and its length capped. Never a request body,
// never a serialised object. DOM-free; Node-tested
// (tests/errorLog.node.test.ts).

import { ERROR_LOG_SIZE, type CapturedError, type ErrorKind } from "./errorCapture.ts";

export type ErrorEntry = {
  /** ISO time of the latest occurrence. */
  at: string;
  route: string;
  kind: ErrorKind;
  message: string;
  stack: string[];
  /** Identical consecutive occurrences collapse into one entry. */
  count: number;
};

export const MAX_MESSAGE_CHARS = 300;
export const MAX_FRAMES = 5;
export const MAX_FRAME_CHARS = 200;

function cap(s: string, n: number): string {
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

// "?…" glued to something (a URL or a hash route), up to whitespace. A stack
// frame's ":line:col)" after the query is kept, so the frame still points
// somewhere. A sentence's "? " has nothing glued after it and survives.
const QUERY = /(?<=\S)\?\S+/g;
const FRAME_TAIL = /(?::\d+){1,2}\)?$|\)$/;
const SECRET = /\b((?:access_token|refresh_token|api_key|apikey|token|password|secret)\s*[=:]\s*)[^\s&;,)'"]+/gi;
const AUTHORIZATION = /\bAuthorization\b\s*[:=]\s*(?:(?:Bearer|Basic|Token)\s+)?[^\s,;]+/gi;
const BEARER = /\bBearer\s+[\w.~+/=-]+/gi;

/** Remove URL query strings and token-like values from one line of text. */
export function redact(text: string): string {
  return text
    .replace(QUERY, (q) => q.match(FRAME_TAIL)?.[0] ?? "")
    .replace(AUTHORIZATION, "Authorization: [redacted]")
    .replace(BEARER, "Bearer [redacted]")
    .replace(SECRET, "$1[redacted]");
}

function isErrorLike(v: unknown): v is { name?: unknown; message: string; stack?: unknown } {
  if (v instanceof Error) return true;
  const o = v as { message?: unknown; stack?: unknown } | null;
  return typeof o === "object" && o !== null && typeof o.message === "string" && typeof o.stack === "string";
}

/** Message and first frames of anything thrown. A non-Error object is named by
 *  its type only: it may be an API payload, and is never serialised. */
export function describeError(reason: unknown): { message: string; stack: string[] } {
  let message: string;
  let stack: string[] = [];
  if (isErrorLike(reason)) {
    const name = typeof reason.name === "string" ? reason.name : "";
    message = name && reason.message ? `${name}: ${reason.message}` : reason.message || name || "Error";
    if (typeof reason.stack === "string") {
      const lines = reason.stack.split("\n").map((l) => l.trim()).filter(Boolean);
      // V8 puts the message (possibly several lines of it) first and prefixes
      // every frame with "at "; Firefox and Safari list frames only.
      const v8 = lines.some((l) => l.startsWith("at "));
      stack = (v8 ? lines.filter((l) => l.startsWith("at ")) : lines)
        .slice(0, MAX_FRAMES)
        .map((l) => cap(redact(l), MAX_FRAME_CHARS));
    }
  } else if (typeof reason === "string") {
    message = reason;
  } else if (typeof reason === "number" || typeof reason === "boolean" || typeof reason === "bigint") {
    message = String(reason);
  } else {
    message = `Non-Error value thrown (${reason === null ? "null" : typeof reason})`;
  }
  return { message: cap(redact(message.replace(/\s*\n\s*/g, " ")), MAX_MESSAGE_CHARS), stack };
}

/** The captured errors as redacted entries, oldest first. Consecutive entries
 *  that read the same after redaction merge (their counts add up), and only
 *  the last ERROR_LOG_SIZE remain. */
export function errorEntries(captured: readonly CapturedError[]): ErrorEntry[] {
  const out: ErrorEntry[] = [];
  for (const c of captured) {
    const { message, stack } = describeError(c.reason);
    const at = new Date(c.at).toISOString();
    const last = out.at(-1);
    if (
      last && last.kind === c.kind && last.route === c.route && last.message === message &&
      last.stack.join("\n") === stack.join("\n")
    ) {
      last.at = at;
      last.count += c.count;
    } else {
      out.push({ at, route: c.route, kind: c.kind, message, stack, count: c.count });
    }
  }
  return out.slice(-ERROR_LOG_SIZE);
}
