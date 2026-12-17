// The whole way: a connection made in the console, the message Radarr sends, and the
// imported film in the search results.
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

test("an import in Radarr is searchable shortly after", async ({ page, request, playwright }, info) => {
  test.setTimeout(240_000);
  const libraries = (await (await request.get("/api/v1/libraries")).json()) as { name: string; root_path: string }[];
  const root = libraries.find((l) => l.name === "Sample")!.root_path;
  const film = `Quokka Holiday ${info.retry} (2026)`;

  await page.goto("/#/admin/imports");
  await page.getByRole("button", { name: "Add connection…" }).click();
  await page.getByLabel("Name").fill(`Radarr ${info.retry}`);
  await page.getByRole("button", { name: "Add", exact: true }).click();
  const setup = page.getByRole("dialog", { name: /^Set up Radarr/ });
  await expect(setup.locator("code")).toHaveCount(2);
  const [url, password] = await setup.locator("code").allTextContents();
  await setup.getByRole("tab", { name: "Another tool" }).click();
  await expect(setup.getByText(`curl -u "filearr:${password}"`)).toBeVisible();
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/imports-tool.png` });
  await setup.getByRole("button", { name: "Done" }).click();
  await expect(page.getByText("waiting for the first message")).toBeVisible();

  // The app is not a browser: it has no session.
  const radarr = await playwright.request.newContext({ storageState: undefined });
  const send = (data: object, secret = password) =>
    radarr.post(url, {
      data,
      headers: { Authorization: `Basic ${Buffer.from(`filearr:${secret}`).toString("base64")}` },
    });
  expect((await send({ eventType: "Test" }, "wrong")).status()).toBe(401);
  expect((await send({ eventType: "Test", instanceName: "Radarr" })).status()).toBe(200);
  await expect(page.getByText("connected", { exact: true })).toBeVisible({ timeout: 20_000 });

  mkdirSync(join(root, "Films", film));
  writeFileSync(join(root, "Films", film, `${film}.mkv`), Buffer.alloc(3000, 7));
  const said = await send({
    eventType: "Download",
    instanceName: "Radarr",
    movie: { id: 1, title: "Quokka Holiday", folderPath: `/movies/${film}` },
    movieFile: { relativePath: `${film}.mkv`, path: `/movies/${film}/${film}.mkv` },
  });
  expect(await said.json()).toMatchObject({ folders: 0, unmatched: 1 });

  // Radarr calls the folder /movies; Filearr worked out which one that is.
  if (process.env.SHOTS) {
    await page.getByRole("button", { name: /^Use / }).waitFor({ timeout: 20_000 });
    await page.screenshot({ path: `${process.env.SHOTS}/imports.png` });
  }
  await page.getByRole("button", { name: "Use /movies → Sample / Films" }).click({ timeout: 20_000 });
  await expect(page.getByLabel("Folder in the app")).toHaveValue("/movies");
  await expect(page.getByRole("button", { name: /^Use / })).toHaveCount(0);

  await expect
    .poll(
      async () => (await (await request.get("/api/v1/search?q=quokka")).json()).hits.map((h: { filename: string }) => h.filename),
      { timeout: 90_000, intervals: [2000] },
    )
    .toContain(`${film}.mkv`);

  // Any other tool: just the path, as curl sends it.
  const extra = `Numbat Picnic ${info.retry}.mkv`;
  writeFileSync(join(root, "Films", extra), Buffer.alloc(3000, 8));
  const asked = await radarr.post(url, {
    form: { path: `/movies/${extra}` },
    headers: { "X-Api-Key": password },
  });
  expect(await asked.json()).toEqual({ event: "Scan request", folders: 1, unmatched: 0 });
  await expect
    .poll(
      async () => (await (await request.get("/api/v1/search?q=numbat")).json()).hits.map((h: { filename: string }) => h.filename),
      { timeout: 90_000, intervals: [2000] },
    )
    .toContain(extra);
});
