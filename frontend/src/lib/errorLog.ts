// Client error log (P10 ruling 11) — the redacted, bounded text About's
// "Copy as Markdown" appends (clientErrorsMarkdown; kept here rather than in
// ./about, whose module App.svelte pulls into the entry chunk). Built on demand from ./errorCapture's raw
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
/** How much of a message / frame is read at all, before redaction. Larger
 *  than the caps so a secret straddling the cap is still recognised. */
export const MESSAGE_SCAN_CHARS = 2000;
export const FRAME_SCAN_CHARS = 400;

function cap(s: string, n: number): string {
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

// Every pattern below is linear on its own input: a repeated part is either
// bounded ({0,n}) or anchored by a fixed token before it, so no input makes
// one search position re-scan the rest of the string. describeError also
// slices its input before redacting (MESSAGE_SCAN_CHARS / FRAME_SCAN_CHARS),
// so a megabyte message costs no more than a short one.

// A browse route inside text keeps its library id; the folder path after it
// (encoded or not) is a real file path. Same cut as ./errorCapture.routeOf.
const BROWSE = /(#\/browse\/[^/\s?#]{0,100}\/)[^\s)'"]+/g;
// "?…" glued to something (a URL or a hash route), up to whitespace. A stack
// frame's ":line:col)" after the query is kept, so the frame still points
// somewhere. A sentence's "? " has nothing glued after it and survives.
const QUERY = /(?<=\S)\?\S+/g;
const FRAME_TAIL = /(?::\d{1,10}){1,2}\)?$|\)$/;
// scheme://user:pass@host -> scheme://[redacted]@host
const USERINFO = /\b([a-z][a-z\d+.-]{0,20}:\/\/)[^\s/@]+@/gi;
// A secret-looking name: token, key, apikey, password, passwd, secret, alone
// or as the last part of a longer name (csrf_token, session_key).
const NAME = String.raw`(?:[\w-]{0,40}[_-])?(?:token|key|apikey|password|passwd|secret)`;
// "api_key": "…" in a JSON body that ended up in a message.
const JSON_SECRET = new RegExp(String.raw`("${NAME}"\s{0,10}:\s{0,10})"(?:[^"\\]|\\.)*"`, "gi");
// name=value (query fragments, log lines). Only `=`: a bare "key: not found"
// or "Unexpected token: <" is prose, not a secret.
const SECRET = new RegExp(String.raw`\b(${NAME}\b\s{0,10}=\s{0,10})[^\s&;,)'"]+`, "gi");
// The colon form only for header-style names: X-…-Key, X-…-Token.
const HEADER_SECRET = /\b(X-[\w-]{0,40}-(?:Key|Token)\s{0,10}:\s{0,10})[^\s,;]+/gi;
const AUTHORIZATION = /\bAuthorization\b\s{0,10}[:=]\s{0,10}(?:(?:Bearer|Basic|Token)\s{1,10})?[^\s,;]+/gi;
// A cookie header's value runs to the end of the line.
const COOKIE = /\b((?:Set-)?Cookie\s{0,10}:)[^\r\n]*/gi;
const BEARER = /\bBearer\s{1,10}[\w.~+/=-]+/gi;

/** Remove browse paths, URL query strings, URL credentials and token-like
 *  values from one line of text. */
export function redact(text: string): string {
  return text
    .replace(BROWSE, "$1…")
    .replace(QUERY, (q) => q.match(FRAME_TAIL)?.[0] ?? "")
    .replace(USERINFO, "$1[redacted]@")
    .replace(AUTHORIZATION, "Authorization: [redacted]")
    .replace(COOKIE, "$1 [redacted]")
    .replace(BEARER, "Bearer [redacted]")
    .replace(HEADER_SECRET, "$1[redacted]")
    .replace(JSON_SECRET, '$1"[redacted]"')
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
        .map((l) => cap(redact(l.slice(0, FRAME_SCAN_CHARS)), MAX_FRAME_CHARS));
    }
  } else if (typeof reason === "string") {
    message = reason;
  } else if (typeof reason === "number" || typeof reason === "boolean" || typeof reason === "bigint") {
    message = String(reason);
  } else {
    message = `Non-Error value thrown (${reason === null ? "null" : typeof reason})`;
  }
  // Line breaks (\n, \r\n, \r) and the spaces around them become one space.
  // Split + trim rather than /\s*[\r\n]+\s*/, which re-scans a long run of
  // spaces from every position.
  const flat = message
    .slice(0, MESSAGE_SCAN_CHARS)
    .split(/[\r\n]+/)
    .map((l) => l.trim())
    .filter(Boolean)
    .join(" ");
  return { message: cap(redact(flat), MAX_MESSAGE_CHARS), stack };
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

/** The "Recent client errors" section of About's Markdown dump, oldest first.
 *  One list item per entry: a header line, the message as a code span, and
 *  the stack frames in a fenced code block — all literal text, so nothing in
 *  an error message renders as Markdown. Ends with a newline. */
export function clientErrorsMarkdown(errors: readonly ErrorEntry[]): string {
  const items = errors.flatMap((e) => [
    `- ${e.at} · ${e.kind} · ${e.route}${e.count > 1 ? ` · ×${e.count}` : ""}`,
    `  ${codeSpan(e.message)}`,
    ...(e.stack.length
      ? ["  ```", ...e.stack.map((f) => `  ${f.replace(/`{3,}/g, (m) => m.split("").join(" "))}`), "  ```"]
      : []),
  ]);
  return `## Recent client errors\n\n${items.length ? items.join("\n") : "None recorded in this tab."}\n`;
}

/** `text` as a Markdown code span whose fence is longer than any backtick run
 *  inside it (CommonMark), padded when the text starts or ends with one. */
export function codeSpan(text: string): string {
  const longest = Math.max(0, ...(text.match(/`+/g) ?? []).map((r) => r.length));
  const fence = "`".repeat(longest + 1);
  const pad = text.startsWith("`") || text.endsWith("`") ? " " : "";
  return `${fence}${pad}${text}${pad}${fence}`;
}
