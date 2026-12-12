// Task 7 overflow sweep: static dist server + mock filearr API (signed-in admin).
// usage: node mock.mjs <dist> <port> [logFile]
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { routes } from "./mockdata.mjs";
const [dist, port, logFile] = process.argv.slice(2);
http.createServer((req, res) => {
  const u = req.url;
  if (u.startsWith("/api/v1/")) {
    const p = u.slice(7);
    const r = routes.find(([m, re]) => (m === "*" || m === req.method) && re.test(p));
    if (logFile) fs.appendFileSync(logFile, `${r ? 200 : 404} ${req.method} ${p}\n`);
    let body = "";
    req.on("data", (c) => (body += c));
    req.on("end", () => {
      if (!r) { res.writeHead(404, { "content-type": "application/json" }); return res.end(JSON.stringify({ detail: "not mocked" })); }
      const out = r[2](p, body);
      if (out === undefined) { res.writeHead(204); return res.end(); }
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify(out));
    });
    return;
  }
  // Serve only files inside dist: anything resolving outside it (../ etc.) gets the SPA shell.
  const root = path.resolve(dist);
  let f = path.resolve(root, "." + path.posix.normalize("/" + decodeURIComponent(u.split("?")[0])));
  if (!f.startsWith(root + path.sep) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) f = path.join(root, "index.html");
  const ct = { ".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml", ".webmanifest": "application/manifest+json", ".json": "application/json" }[path.extname(f)] ?? "application/octet-stream";
  res.writeHead(200, { "content-type": ct });
  fs.createReadStream(f).pipe(res);
}).listen(Number(port), "127.0.0.1");
