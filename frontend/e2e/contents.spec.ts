// A file whose contents change while its date stays: reported on the Health page
// after the nightly check, and accepted with "Mark as checked".
import { mkdirSync, statSync, utimesSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { expect, test, type APIRequestContext } from "@playwright/test";

type Lib = { id: string; name: string; root_path: string; verify_files: boolean };

async function runCheck(request: APIRequestContext, origin: string) {
  type Job = { key: string; last_run: { job_id: number; status: string } | null };
  const last = async () =>
    ((await (await request.get("/api/v1/system/maintenance")).json()) as { tasks: Job[] }).tasks
      .find((j) => j.key === "verify_files")?.last_run ?? null;
  const was = (await last())?.job_id ?? null;
  await expect
    .poll(async () => (await request.post("/api/v1/system/maintenance/verify_files/run",
      { headers: { Origin: origin } })).status(), { timeout: 20_000 })
    .toBe(202);
  await expect
    .poll(async () => {
      const run = await last();
      return run && run.job_id !== was ? run.status : null;
    }, { timeout: 40_000 })
    .toBe("succeeded");
}

test("changed contents are reported until someone accepts them", async ({ page, request }, info) => {
  test.setTimeout(120_000);
  const origin = new URL(info.project.use.baseURL!).origin;
  const libs = (await (await request.get("/api/v1/libraries")).json()) as Lib[];
  const { id, root_path } = libs.find((l) => l.name === "Sample")!;
  // A folder of its own in the shared library: other tests count libraries.
  const folder = `contents-${info.retry}`;
  mkdirSync(join(root_path, folder), { recursive: true });
  const file = join(root_path, folder, "letter.txt");
  writeFileSync(file, "the original letter\n");
  const scan = await request.post(`/api/v1/libraries/${id}/scan/targeted`,
    { data: { path: folder }, headers: { Origin: origin } });
  expect(scan.ok(), await scan.text()).toBe(true);
  // The catalog has the file once the folder's scan has finished.
  await expect
    .poll(async () => {
      type Run = { status: string; rel_path: string | null };
      const all = (await (await request.get(`/api/v1/scans?library_id=${id}`)).json()) as Run[];
      return all.some((r) => r.status === "finished" && r.rel_path === folder);
    }, { timeout: 40_000 })
    .toBe(true);

  const on = await request.patch(`/api/v1/libraries/${id}`,
    { data: { verify_files: true }, headers: { Origin: origin } });
  expect(on.ok(), await on.text()).toBe(true);
  try {
    await runCheck(request, origin); // the first reading records the checksum
    const { atime, mtime } = statSync(file);
    writeFileSync(file, "the altered letters\n"); // same length, 20 bytes
    utimesSync(file, atime, mtime);
    await runCheck(request, origin);

    await page.goto("/#/health");
    const said = page.getByText("1 file in Sample changed without a new date");
    await expect(async () => {
      await page.getByRole("button", { name: "Check now" }).click();
      await expect(said).toBeVisible({ timeout: 4000 });
    }).toPass({ timeout: 30_000 });
    await expect(page.getByText(`${folder}/letter.txt`)).toBeVisible();
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/contents.png` });

    await page.getByRole("button", { name: /^Mark as checked: 1 file in Sample/ }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Mark as checked" }).click();
    await expect(said).toHaveCount(0, { timeout: 15_000 });
  } finally {
    await request.patch(`/api/v1/libraries/${id}`,
      { data: { verify_files: false }, headers: { Origin: origin } });
  }
});

test("the library settings have the switch", async ({ page }) => {
  await page.goto("/#/libraries");
  await page.getByRole("button", { name: "More actions for Sample" }).click();
  await page.getByRole("menuitem", { name: "Edit…" }).click();
  await expect(page.getByRole("checkbox", { name: /Check file contents/ })).toBeVisible();
});
