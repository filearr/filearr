// Things people do, start to finish, and what a deployed update does to an open tab.
import { createServer, request as httpRequest } from "node:http";
import type { AddressInfo } from "node:net";

import { expect, test } from "@playwright/test";

test("search finds a file, the detail opens, the link restores it", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("searchbox").or(page.getByRole("combobox", { name: /search/i })).first().fill("example");
  const row = page.getByRole("row").filter({ hasText: "trailer" }).first();
  await expect(row).toBeVisible();
  await row.getByText(/trailer/).first().click();
  await expect(page.getByRole("dialog")).toContainText("Example (2017)-trailer.mkv");
});

test("a comma in a filter value stays one filter", async ({ page }) => {
  const asked: string[] = [];
  page.on("request", (r) => {
    const u = new URL(r.url());
    if (u.pathname === "/api/v1/search") asked.push(u.searchParams.getAll("principal").join("|"));
  });
  await page.goto(`/#/search?principal=${encodeURIComponent("Doe\\, John,Roe")}`);
  await expect(page.getByText("readable by: Doe, John")).toBeVisible();
  expect(asked.at(-1)).toBe("Doe, John|Roe");
});

test("browse: says which files of a folder exist nowhere else", async ({ page }) => {
  await page.goto("/#/libraries");
  await page.getByRole("link", { name: /browse/i }).or(page.getByRole("button", { name: /browse/i })).first().click();
  await page.getByRole("button", { name: "Copies elsewhere?" }).click();
  const panel = page.getByRole("region", { name: "Copies elsewhere" });
  await expect(panel.getByText(/only here/).first()).toBeVisible();
  await panel.getByRole("listitem").first().getByRole("button").click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await panel.getByRole("button", { name: "Close" }).click();
  await expect(panel).toBeHidden();
});

test("browse: paging through files keeps the folders", async ({ page }) => {
  await page.goto("/#/libraries");
  await page.getByRole("link", { name: /browse/i }).or(page.getByRole("button", { name: /browse/i })).first().click();
  await expect(page.getByRole("main")).toContainText("Pictures");
  await page.getByText("Pictures").first().click();
  await expect(page.getByRole("main")).toContainText("photo-00.jpg");
});

test("timeline: files without a date have their own bar", async ({ page }) => {
  await page.goto("/#/timeline");
  await page.getByRole("button", { name: /no date/ }).click();
  await expect(page).toHaveURL(/mtime_lte=/);
  await expect(page.getByRole("main")).toContainText("no-date.csv");
});

test("agents that stopped calling in are not shown as fine", async ({ page }) => {
  await page.goto("/#/agents/fleet");
  await expect(page.getByRole("main")).toContainText("offline");
});

for (const [who, rowActions] of [["viewer", null], ["member", ["Scan a folder…", "Diagnose…"]]] as const)
test(`a ${who} sees only what the role may do and gets no errors`, async ({ browser, baseURL }) => {
  const ctx = await browser.newContext({ baseURL, storageState: `e2e/.state/${who}.json`, serviceWorkers: "block" });
  const page = await ctx.newPage();
  const refused: string[] = [];
  page.on("response", (r) => {
    if (r.status() === 401 || r.status() === 403) refused.push(new URL(r.url()).pathname);
  });
  for (const route of ["search", "libraries", "browse", "timeline", "reports", "alerts", "jobs/queues", "account"]) {
    await page.goto(`/#/${route}`);
    await page.waitForTimeout(800);
  }
  expect(refused).toEqual([]);
  await page.goto("/#/libraries");
  await expect(page.getByRole("button", { name: "Browse" }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Add library…" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Scan", exact: true })).toHaveCount(rowActions ? 1 : 0);
  const more = page.getByRole("button", { name: /^More actions/ });
  await expect(more).toHaveCount(rowActions ? 1 : 0);
  if (rowActions) {
    await more.click();
    await expect(page.getByRole("menuitem")).toHaveText([...rowActions]);
    await page.keyboard.press("Escape");
  }
  await page.goto("/#/admin/users");
  await expect(page.getByRole("main")).toContainText(/admin/i);
  await expect(page.getByRole("button", { name: /create user|add user/i })).toHaveCount(0);
  await ctx.close();
});

test("dark theme is there at the first paint", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  // Hold the app itself back: only the document and its blocking script have run.
  await page.route(/\/assets\/.*\.js/, () => {});
  await page.goto("/", { waitUntil: "commit" });
  await expect(page.locator("html")).toHaveClass(/dark/);
});

test("a page that crashes leaves the navigation working", async ({ page }) => {
  // The list view gets something it cannot render.
  await page.route("**/api/v1/libraries*", (r) => r.fulfill({ json: [null] }));
  await page.goto("/#/libraries");
  await expect(page.getByRole("main")).toContainText(/ran into a problem|failed|error/i);
  await page.getByRole("link", { name: "Help" }).first().click();
  await expect(page.getByRole("main")).toContainText(/search/i);
});

test("a chunk an update removed reloads the page once", async ({ page }) => {
  await page.goto("/#/help");
  await expect(page.getByRole("main")).toContainText(/search/i);
  let refused = 0;
  await page.route(/\/assets\/TimelinePage-.*\.js/, (r) => {
    refused += 1;
    return refused === 1 ? r.fulfill({ status: 404, body: "gone" }) : r.continue();
  });
  await page.goto("/#/timeline");
  await expect(page.getByRole("heading", { name: "Timeline" })).toBeVisible();
  expect(refused).toBe(2);
});

test.describe("service worker", () => {
  test.use({ serviceWorkers: "allow" });

  test("a new version waits until the person accepts it", async ({ page, baseURL }) => {
    // Requests for the worker script do not go through page.route, so the "update"
    // happens in a small proxy in front of the server.
    let updated = false;
    const proxy = createServer((req, res) => {
      const up = httpRequest(new URL(req.url!, baseURL), { method: req.method, headers: req.headers }, (r) => {
        const { "content-length": _length, ...headers } = r.headers;
        res.writeHead(r.statusCode!, headers);
        r.pipe(res, { end: false });
        r.on("end", () => res.end(updated && req.url === "/sw.js" ? "\n// v2" : ""));
      });
      // Compression would hide the appended line, a 304 the whole change.
      for (const h of ["accept-encoding", "if-none-match", "if-modified-since"]) up.removeHeader(h);
      req.pipe(up);
    });
    await new Promise<void>((ok) => proxy.listen(0, "127.0.0.1", ok));
    const url = `http://127.0.0.1:${(proxy.address() as AddressInfo).port}/`;
    try {
      const ready = () => page.evaluate(() => navigator.serviceWorker.ready.then(() => undefined));
      await page.goto(`${url}#/help`);
      await ready();
      await page.reload(); // from now on the worker serves the page
      await ready();
      const loads: string[] = [];
      page.on("framenavigated", (f) => loads.push(f.url()));
      updated = true;
      await page.evaluate(() =>
        navigator.serviceWorker.getRegistration().then((r) => r!.update()).then(() => undefined));
      await expect(page.getByText("A new version of Filearr is ready.").first()).toBeVisible();
      expect(loads, "reloads before accepting").toEqual([]);
      await page.getByRole("button", { name: "Reload" }).click();
      await expect.poll(() => loads.length).toBeGreaterThan(0);
    } finally {
      proxy.closeAllConnections();
      proxy.close();
    }
  });
});

test("a report streams to disk under its own name", async ({ page }) => {
  await page.goto("/#/reports");
  const [status, name] = await page.evaluate(async () => {
    const r = await fetch("/api/v1/reports/library_health?format=csv", { method: "HEAD" });
    return [r.status, r.headers.get("content-disposition")];
  });
  expect(status).toBe(200);
  expect(name).toMatch(/^attachment; filename="filearr-library_health-\d{8}\.csv"$/);

  await page.getByText("Library health", { exact: false }).first().click();
  await page.getByRole("button", { name: /^Download/ }).first().click();
  const started = page.waitForEvent("download");
  await page.getByRole("menuitem", { name: /CSV/i }).or(page.getByRole("button", { name: /CSV/i })).first().click();
  expect((await started).suggestedFilename()).toMatch(/^filearr-library_health-\d{8}\.csv$/);
});

test("a library's rarer actions sit in a menu, by mouse and keyboard", async ({ page }) => {
  await page.goto("/#/libraries");
  const more = page.getByRole("button", { name: /^More actions for/ }).first();
  await more.click();
  await expect(page.getByRole("menuitem")).toHaveText(["Scan a folder…", "Edit…", "Diagnose…", "Delete…"]);
  await page.getByRole("menuitem", { name: "Edit…" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  // Focus is inside the dialog, not back on the button that opened the menu.
  await expect.poll(() => dialog.evaluate((d) => d.contains(document.activeElement))).toBe(true);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);

  await more.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("menuitem", { name: "Scan a folder…" })).toBeFocused();
  // The menu settles its focus over a few frames after opening; a key pressed
  // within them, faster than anyone types, can be undone.
  await expect(async () => {
    await page.keyboard.press("End");
    await expect(page.getByRole("menuitem", { name: "Delete…" })).toBeFocused({ timeout: 200 });
  }).toPass();
  await page.keyboard.press("Escape");
  await expect(more).toBeFocused();
});

test("reports are grouped and explain themselves once chosen", async ({ page }) => {
  await page.goto("/#/reports");
  await expect(page.getByRole("complementary").getByRole("heading", { level: 3 })).toHaveText(
    ["Catalog health", "Space and duplicates", "Missing media", "Permissions"]);
  await page.getByRole("button", { name: /^Changes \(drift\)/ }).click();
  await expect(page.getByRole("heading", { name: "Permissions: changes (drift)" })).toBeVisible();
  await page.getByText("About this report").click();
  await expect(page.getByText(/consecutive permission snapshots/)).toBeVisible();
});

test("jobs: a disk that does not answer is not called a full disk", async ({ page }) => {
  let disk: Record<string, unknown> = {
    status: "unknown", low: [], paths: [], computed_at: null, stale: false, pending_refresh: true,
  };
  await page.route("**/api/v1/system/jobs/summary", async (r) => {
    const res = await r.fetch();
    await r.fulfill({ response: res, json: { ...(await res.json()), disk } });
  });
  await page.goto("/#/jobs/queues");
  await expect(page.getByText("Database", { exact: false }).first()).toBeVisible();
  await expect(page.getByText(/low disk space/i)).toHaveCount(0);
  await expect(page.getByText("Disk space", { exact: true })).toHaveCount(0);
  // An answer from two hours ago says so.
  const row = {
    label: "tmp", path: "/tmp", total: 100e9, free: 5e9, used: 95e9, pct_free: 5,
    status: "critical", reason: "below the floor", is_pg: false,
  };
  disk = {
    status: "critical", low: [row], paths: [row], stale: true, pending_refresh: true,
    computed_at: new Date(Date.now() - 2 * 3600e3).toISOString(),
  };
  await page.reload();
  await expect(page.getByText("Critically low disk space")).toBeVisible();
  await expect(page.getByText("as of 2 h ago")).toBeVisible();
});
