// Client error log (P10 ruling 11): the capture buffer (../src/lib/errorCapture,
// entry chunk) and the redacted entries built from it (../src/lib/errorLog,
// About's chunk) behind About's "Recent client errors". DOM-free; the window,
// clock and location are injected.
//
// What these defend: the log goes into bug reports people paste in public, so
// it must never carry a query string (search terms, filters), a token, a file
// path from a browse route, or an unbounded stack — and a render loop must not
// flood it.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  ERROR_LOG_SIZE,
  createErrorCapture,
  installErrorCapture,
  routeOf,
  type ErrorCapture,
} from "../src/lib/errorCapture.ts";
import {
  MAX_FRAME_CHARS,
  MAX_FRAMES,
  MAX_MESSAGE_CHARS,
  MESSAGE_SCAN_CHARS,
  clientErrorsMarkdown,
  codeSpan,
  describeError,
  errorEntries,
  redact,
  type ErrorEntry,
} from "../src/lib/errorLog.ts";

// The capture buffer as About reads it: redacted entries.
const entries = (log: ErrorCapture) => errorEntries(log.captured());

const T0 = Date.parse("2026-12-13T10:00:00.000Z");

test("redact strips URL query strings and keeps the frame position", () => {
  assert.equal(redact("GET /api/v1/search?q=secret&page=2 failed"), "GET /api/v1/search failed");
  assert.equal(
    redact("at load (http://127.0.0.1:8484/assets/x.js?v=abc:10:5)"),
    "at load (http://127.0.0.1:8484/assets/x.js:10:5)",
  );
  assert.equal(redact("open #/search?q=tax%20return now"), "open #/search now");
  // A question mark that ends a sentence is not a query string.
  assert.equal(redact("Did it work? No."), "Did it work? No.");
});

test("redact removes token-like substrings and Authorization values", () => {
  assert.equal(redact("bad token=abc123 here"), "bad token=[redacted] here");
  assert.equal(redact("api_key=XYZ;"), "api_key=[redacted];");
  assert.equal(redact("access_token=abc.def"), "access_token=[redacted]");
  assert.equal(redact("Authorization: Bearer abc.def.ghi"), "Authorization: [redacted]");
  assert.equal(redact("sent bearer eyJhbGciOi.x.y"), "sent Bearer [redacted]");
  assert.equal(redact("password=hunter2"), "password=[redacted]");
});

test("routeOf drops the query and the browse path", () => {
  assert.equal(routeOf({ pathname: "/", hash: "#/search?q=private" }), "/#/search");
  assert.equal(routeOf({ pathname: "/", hash: "#/admin/users" }), "/#/admin/users");
  assert.equal(routeOf({ pathname: "/", hash: "" }), "/#/search");
  assert.equal(routeOf({ pathname: "/", hash: "#/browse/lib1/home%2Fme%2Ftaxes" }), "/#/browse/lib1/…");
  assert.equal(routeOf({ pathname: "/app/", hash: "#/jobs/queues?x=1" }), "/app/#/jobs/queues");
  assert.equal(routeOf({ pathname: "/", hash: "#/browse/lib1/" }), "/#/browse/lib1/");
});

test("routeOf logs the page the app resolved, never an unknown first segment", () => {
  // Anything typed after #/ that is not a page renders Search: log that.
  assert.equal(routeOf({ pathname: "/", hash: "#/alice@example.com" }), "/#/search");
  assert.equal(routeOf({ pathname: "/", hash: "#/my%20tax%20return" }), "/#/search");
  // A page that takes no sub, with an extra segment, is an unknown route too.
  assert.equal(routeOf({ pathname: "/", hash: "#/about/private-note" }), "/#/search");
  // A sub-routed page with an unknown sub keeps only the page.
  assert.equal(routeOf({ pathname: "/", hash: "#/admin/someone-typed-this" }), "/#/admin");
});

test("redact cuts a browse path inside text, encoded or not", () => {
  assert.equal(redact("at #/browse/lib1/home%2Fme%2Ftaxes now"), "at #/browse/lib1/… now");
  assert.equal(redact("http://h/#/browse/lib1/home/me/taxes.pdf failed"), "http://h/#/browse/lib1/… failed");
  assert.equal(redact("(#/browse/lib1/a%2Fb)"), "(#/browse/lib1/…)");
});

test("redact: JSON-quoted secret keys", () => {
  assert.equal(redact('{"api_key":"abc","x":1}'), '{"api_key":"[redacted]","x":1}');
  assert.equal(redact('body {"token": "t.o.k"}'), 'body {"token": "[redacted]"}');
  assert.equal(redact('{"password":"p\\"w"}'), '{"password":"[redacted]"}');
});

test("redact: hyphenated secret headers", () => {
  assert.equal(redact("X-Api-Key: abc123"), "X-Api-Key: [redacted]");
  assert.equal(redact("sent X-Auth-Token: zz.yy"), "sent X-Auth-Token: [redacted]");
});

test("redact: *_token= and *_key= suffixes", () => {
  assert.equal(redact("csrf_token=abc"), "csrf_token=[redacted]");
  assert.equal(redact("session_key=abc&x=1"), "session_key=[redacted]&x=1");
  // A word that merely ends in "key" is not a secret name.
  assert.equal(redact("monkey=banana"), "monkey=banana");
});

test("redact: password=, passwd=, secret=", () => {
  assert.equal(redact("password=hunter2"), "password=[redacted]");
  assert.equal(redact("passwd=hunter2"), "passwd=[redacted]");
  assert.equal(redact("secret=s3"), "secret=[redacted]");
});

test("redact: URL userinfo", () => {
  assert.equal(redact("GET https://bob:pa55@host.lan/x failed"), "GET https://[redacted]@host.lan/x failed");
  assert.equal(redact("smb://user@nas/share"), "smb://[redacted]@nas/share");
  // An address in a message without a scheme is left alone.
  assert.equal(redact("mailto alice@example.com"), "mailto alice@example.com");
});

test("describeError: an Error keeps its name, a non-Error object keeps only its type", () => {
  const e = new TypeError("x is not a function");
  e.stack = "TypeError: x is not a function\n    at a (http://h/assets/a.js:1:2)\n    at b (http://h/assets/b.js:3:4)";
  const d = describeError(e);
  assert.equal(d.message, "TypeError: x is not a function");
  assert.deepEqual(d.stack, ["at a (http://h/assets/a.js:1:2)", "at b (http://h/assets/b.js:3:4)"]);

  assert.deepEqual(describeError("plain string"), { message: "plain string", stack: [] });
  // An object may be an API payload: never serialise it.
  assert.deepEqual(describeError({ name: "user@example.com", rows: [1] }), {
    message: "Non-Error value thrown (object)",
    stack: [],
  });
  assert.deepEqual(describeError(undefined), { message: "Non-Error value thrown (undefined)", stack: [] });
});

test("describeError caps the message, the frame count and each frame", () => {
  const e = new Error("m".repeat(1000));
  const frames = Array.from({ length: 12 }, (_, i) => `    at f${i} (http://h/${"p".repeat(400)}.js?q=1:1:1)`);
  e.stack = [`Error: ${"m".repeat(1000)}`, ...frames].join("\n");
  const d = describeError(e);
  assert.ok(d.message.length <= MAX_MESSAGE_CHARS, `message ${d.message.length}`);
  assert.ok(d.message.endsWith("…"));
  assert.equal(d.stack.length, MAX_FRAMES);
  for (const f of d.stack) {
    assert.ok(f.length <= MAX_FRAME_CHARS, `frame ${f.length}`);
    assert.ok(!f.includes("?q="));
  }
  assert.ok(d.stack[0].startsWith("at f0 "));
});

test("describeError strips a query string before truncating the stack frame", () => {
  const e = new Error("boom");
  e.stack = "Error: boom\n    at x (http://h/assets/x.js?token=abc:1:1)";
  assert.deepEqual(describeError(e).stack, ["at x (http://h/assets/x.js:1:1)"]);
});

test("Firefox-style stacks (no message line) keep their first frame", () => {
  const e = new Error("boom");
  e.stack = "f@http://h/assets/a.js:1:2\ng@http://h/assets/b.js:3:4\n";
  assert.deepEqual(describeError(e).stack, ["f@http://h/assets/a.js:1:2", "g@http://h/assets/b.js:3:4"]);
});

test("the log keeps the last 20 entries, oldest dropped first", () => {
  let t = T0;
  const log = createErrorCapture({ now: () => t, route: () => "/#/search" });
  for (let i = 0; i < ERROR_LOG_SIZE + 5; i++) {
    t += 1000;
    log.record("error", new Error(`e${i}`));
  }
  const all = entries(log);
  assert.equal(all.length, ERROR_LOG_SIZE);
  assert.equal(all[0].message, "Error: e5");
  assert.equal(all.at(-1)!.message, `Error: e${ERROR_LOG_SIZE + 4}`);
});

test("an entry carries time, route, kind, redacted message, count", () => {
  const log = createErrorCapture({ now: () => T0, route: () => routeOf({ pathname: "/", hash: "#/search?q=x" }) });
  log.record("render", "failed at /api/v1/files?path=/home/me");
  assert.deepEqual(entries(log), [
    {
      at: "2026-12-13T10:00:00.000Z",
      route: "/#/search",
      kind: "render",
      message: "failed at /api/v1/files",
      stack: [],
      count: 1,
    },
  ]);
});

test("identical consecutive entries collapse into a count; a different one breaks the run", () => {
  let t = T0;
  const log = createErrorCapture({ now: () => t, route: () => "/#/jobs" });
  const boom = () => {
    const e = new Error("boom");
    e.stack = "Error: boom\n    at a (http://h/a.js:1:1)";
    return e;
  };
  log.record("render", boom());
  t += 5000;
  log.record("render", boom());
  log.record("render", boom());
  assert.equal(entries(log).length, 1);
  assert.equal(entries(log)[0].count, 3);
  // The latest occurrence's time.
  assert.equal(entries(log)[0].at, new Date(T0 + 5000).toISOString());
  log.record("error", boom()); // different kind
  log.record("render", boom());
  assert.deepEqual(
    entries(log).map((e) => [e.kind, e.count]),
    [["render", 3], ["error", 1], ["render", 1]],
  );
});

test("captured() is a snapshot; clear() empties", () => {
  const log = createErrorCapture({ now: () => T0, route: () => "/" });
  log.record("error", "a");
  const snap = log.captured();
  log.record("error", "b");
  assert.equal(snap.length, 1);
  log.clear();
  assert.equal(entries(log).length, 0);
});

test("a route that cannot be read never breaks recording", () => {
  const log = createErrorCapture({ now: () => T0, route: () => { throw new Error("no location"); } });
  log.record("error", "x");
  assert.equal(entries(log)[0].route, "unknown");
});

// A fake window: just enough of addEventListener to fire events at.
function fakeWindow() {
  const handlers = new Map<string, ((e: unknown) => void)[]>();
  return {
    addEventListener(type: string, fn: (e: unknown) => void) {
      handlers.set(type, [...(handlers.get(type) ?? []), fn]);
    },
    removeEventListener(type: string, fn: (e: unknown) => void) {
      handlers.set(type, (handlers.get(type) ?? []).filter((f) => f !== fn));
    },
    fire(type: string, e: unknown) {
      for (const fn of handlers.get(type) ?? []) fn(e);
    },
    count: (type: string) => (handlers.get(type) ?? []).length,
  };
}

test("installErrorCapture records window errors, rejections and preload failures", () => {
  const win = fakeWindow();
  const log = createErrorCapture({ now: () => T0, route: () => "/#/about" });
  const off = installErrorCapture(win, log);

  win.fire("error", { error: new RangeError("bad"), message: "Uncaught RangeError: bad" });
  win.fire("unhandledrejection", { reason: new Error("nope") });
  win.fire("vite:preloadError", { payload: new Error("Failed to fetch dynamically imported module: http://h/assets/P.js?x=1") });
  assert.deepEqual(
    entries(log).map((e) => [e.kind, e.message]),
    [
      ["error", "RangeError: bad"],
      ["rejection", "Error: nope"],
      ["preload", "Error: Failed to fetch dynamically imported module: http://h/assets/P.js"],
    ],
  );

  off();
  assert.equal(win.count("error") + win.count("unhandledrejection") + win.count("vite:preloadError"), 0);
});

test("a resource-load error (no error object, no message) is ignored", () => {
  const win = fakeWindow();
  const log = createErrorCapture({ now: () => T0, route: () => "/" });
  installErrorCapture(win, log);
  win.fire("error", { target: { tagName: "IMG" } });
  assert.equal(entries(log).length, 0);
  // A cross-origin "Script error." has a message but no error object: kept.
  win.fire("error", { message: "Script error." });
  assert.equal(entries(log)[0].message, "Script error.");
});

test("a render loop of fresh-but-identical errors keeps earlier errors in the log", () => {
  let t = T0;
  const log = createErrorCapture({ now: () => t, route: () => "/#/search" });
  log.record("error", new Error("first"));
  const loop = () => {
    const e = new Error("again");
    e.stack = "Error: again\n    at a (http://h/a.js:1:1)";
    return e;
  };
  for (let i = 0; i < 100; i++) {
    t += 10;
    log.record("render", loop());
  }
  assert.equal(log.captured().length, 2);
  assert.deepEqual(
    entries(log).map((e) => [e.kind, e.message, e.count]),
    [["error", "Error: first", 1], ["render", "Error: again", 100]],
  );
});

test("entries that differ only in what redaction removes merge, counts adding up", () => {
  let t = T0;
  const log = createErrorCapture({ now: () => t, route: () => "/#/search" });
  log.record("rejection", "GET /api/v1/search?q=a failed");
  t += 1000;
  log.record("rejection", "GET /api/v1/search?q=b failed");
  assert.equal(log.captured().length, 2);
  assert.deepEqual(entries(log), [
    { at: new Date(T0 + 1000).toISOString(), route: "/#/search", kind: "rejection", message: "GET /api/v1/search failed", stack: [], count: 2 },
  ]);
});

// About's "Copy as Markdown" appends this section (P10 ruling 11).
test("Recent client errors: 'None recorded' when the log is empty", () => {
  assert.equal(clientErrorsMarkdown([]), "## Recent client errors\n\nNone recorded in this tab.\n");
});

test("Recent client errors lists time, kind, route, count, the message as code and frames fenced", () => {
  const errors: ErrorEntry[] = [
    {
      at: "2026-08-10T11:59:00.000Z",
      route: "/#/search",
      kind: "render",
      message: "TypeError: rows is not iterable",
      stack: ["at SearchPage (http://h/assets/SearchPage-abc.js:1:2)", "at x (http://h/assets/x.js:3:4)"],
      count: 3,
    },
    { at: "2026-08-10T11:59:30.000Z", route: "/#/jobs", kind: "rejection", message: "Error: a | b", stack: [], count: 1 },
  ];
  assert.equal(
    clientErrorsMarkdown(errors),
    [
      "## Recent client errors",
      "",
      "- 2026-08-10T11:59:00.000Z · render · /#/search · ×3",
      "  `TypeError: rows is not iterable`",
      "  ```",
      "  at SearchPage (http://h/assets/SearchPage-abc.js:1:2)",
      "  at x (http://h/assets/x.js:3:4)",
      "  ```",
      "- 2026-08-10T11:59:30.000Z · rejection · /#/jobs",
      "  `Error: a | b`",
      "",
    ].join("\n"),
  );
});

test("client error text stays literal: backticks cannot break out of the code", () => {
  assert.equal(codeSpan("plain *not bold*"), "`plain *not bold*`");
  assert.equal(codeSpan("has `tick` and ``two``"), "``` has `tick` and ``two`` ```");
  assert.equal(codeSpan("`edge"), "`` `edge ``");
  const md = clientErrorsMarkdown([
    { at: "2026-08-10T11:59:00.000Z", route: "/#/search", kind: "error", message: "m", stack: ["at ```evil``` (x.js:1:1)"], count: 1 },
  ]);
  // Only the opening and closing fences are runs of three backticks.
  assert.equal(md.match(/`{3,}/g)?.length, 2);
  assert.match(md, /at ` ` `evil` ` ` \(x\.js:1:1\)/);
});

test("redact: prose with a colon after a secret-looking word is left alone", () => {
  for (const s of ["key: not found", "Unexpected token: <", "password: too short", "Missing secret: check the config"])
    assert.equal(redact(s), s);
});

test("redact: Cookie / Set-Cookie headers", () => {
  assert.equal(redact("Cookie: filearr_session=abc; theme=dark"), "Cookie: [redacted]");
  assert.equal(redact("got Set-Cookie: s=1; HttpOnly"), "got Set-Cookie: [redacted]");
});

test("describeError flattens \\r\\n and bare \\r line breaks too", () => {
  assert.equal(describeError("one\r\n  two\rthree \n four").message, "one two three four");
});

test("a secret just past the message cap is still redacted, not cut in half", () => {
  const msg = "x".repeat(MAX_MESSAGE_CHARS - 10) + " token=abcdefghijklmnop";
  assert.ok(msg.length < MESSAGE_SCAN_CHARS);
  assert.ok(!describeError(msg).message.includes("abcdef"));
});

// Linear time: none of these may take more than a moment, however long the
// thrown text. Each targets one pattern family with a 100k-char string that
// a nested or unbounded quantifier would re-scan from every position.
const ADVERSARIAL: [string, string][] = [
  ["NAME prefix", "a-".repeat(50_000)],
  ["NAME prefix, underscores", "a_".repeat(50_000) + "x"],
  ["USERINFO scheme", "a.".repeat(50_000)],
  ["USERINFO scheme + ://", "a.".repeat(50_000) + "://"],
  ["USERINFO userinfo", "a://" + "b".repeat(100_000)],
  ["BROWSE", "#/browse/" + "l".repeat(100_000)],
  ["QUERY / FRAME_TAIL", "a?" + ":1".repeat(50_000)],
  ["JSON secret", '"token":"'.repeat(11_000)],
  ["header", "X-" + "a-".repeat(50_000)],
  ["Authorization", "Authorization" + " ".repeat(100_000)],
  ["whitespace", " ".repeat(100_000) + "x"],
  ["line breaks", " \r\n".repeat(33_000)],
];

for (const [family, text] of ADVERSARIAL) {
  test(`linear time (${family}): a 100k-char message is described in < 50 ms`, () => {
    const e = new Error(text);
    e.stack = `Error: x\n    at ${text}\n    at ${text}`;
    describeError(e); // warm the regex compiler
    const t0 = performance.now();
    describeError(e);
    describeError(text);
    const ms = performance.now() - t0;
    assert.ok(ms < 50, `${family}: ${ms.toFixed(1)} ms`);
  });
  test(`linear time (${family}): redact() on the raw 100k chars stays bounded`, () => {
    const t0 = performance.now();
    redact(text);
    const ms = performance.now() - t0;
    assert.ok(ms < 50, `${family}: ${ms.toFixed(1)} ms`);
  });
}
