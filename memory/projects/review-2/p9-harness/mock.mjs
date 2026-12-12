// Task 7 overflow sweep: static dist server + mock filearr API (signed-in admin).
// usage: node mock.mjs <dist> <port> [logFile]
// MOCK_DELAY=1 (Task 9 CLS harness) adds a deterministic latency per request so
// async sections arrive late, as on a real stack: API 150-400 ms (FNV-1a hash
// of "METHOD path-without-query", mod 251, + 150); static files other than
// index.html 40-120 ms (hash of the path, mod 81, + 40). Default: no delay.
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { routes } from "./mockdata.mjs";
const [dist, port, logFile] = process.argv.slice(2);
const DELAY = process.env.MOCK_DELAY === "1";
const fnv = (s) => { let h = 0x811c9dc5; for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; } return h; };
const apiDelay = (method, p) => 150 + (fnv(`${method} ${p.split("?")[0]}`) % 251);
const assetDelay = (p) => 40 + (fnv(p) % 81);
http.createServer((req, res) => {
  const u = req.url;
  const later = (ms, fn) => (DELAY && ms ? setTimeout(fn, ms) : fn());
  if (u.startsWith("/api/v1/")) {
    const p = u.slice(7);
    const r = routes.find(([m, re]) => (m === "*" || m === req.method) && re.test(p));
    if (logFile) fs.appendFileSync(logFile, `${r ? 200 : 404} ${req.method} ${p}\n`);
    let body = "";
    req.on("data", (c) => (body += c));
    req.on("end", () => later(apiDelay(req.method, p), () => {
      if (!r) { res.writeHead(404, { "content-type": "application/json" }); return res.end(JSON.stringify({ detail: "not mocked" })); }
      const out = r[2](p, body);
      if (out === undefined) { res.writeHead(204); return res.end(); }
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify(out));
    }));
    return;
  }
  // Serve only files inside dist: anything resolving outside it (../ etc.) gets the SPA shell.
  const root = path.resolve(dist);
  let f = path.resolve(root, "." + path.posix.normalize("/" + decodeURIComponent(u.split("?")[0])));
  if (!f.startsWith(root + path.sep) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) f = path.join(root, "index.html");
  const ct = { ".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml", ".webmanifest": "application/manifest+json", ".json": "application/json" }[path.extname(f)] ?? "application/octet-stream";
  later(f.endsWith("index.html") ? 0 : assetDelay(f.slice(root.length)), () => {
    res.writeHead(200, { "content-type": ct });
    fs.createReadStream(f).pipe(res);
  });
}).listen(Number(port), "127.0.0.1");
