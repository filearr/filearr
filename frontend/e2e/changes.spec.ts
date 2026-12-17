// A folder full of locked files, the warning on the Health page, and taking it off.
import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

test("a scan that finds locked files warns until someone has looked", async ({ page, request }, info) => {
  test.setTimeout(120_000);
  type Lib = { id: string; name: string; root_path: string };
  const { id, root_path } = ((await (await request.get("/api/v1/libraries")).json()) as Lib[]).find((l) => l.name === "Sample")!;
  // A folder of its own in the shared library: other tests count libraries.
  const folder = `locked-${info.retry}`;
  mkdirSync(join(root_path, folder), { recursive: true });
  const file = (i: number) => join(root_path, folder, `${i}.txt`);
  const numbers = Array.from({ length: 25 }, (_, i) => i);
  for (const i of numbers) writeFileSync(file(i), `note ${i}`);
  const scan = async (runs: number) => {
    const asked = await request.post(`/api/v1/libraries/${id}/scan/targeted`, {
      data: { path: folder },
      headers: { Origin: new URL(info.project.use.baseURL!).origin },
    });
    expect(asked.ok(), await asked.text()).toBe(true);
    await expect
      .poll(async () => {
        type Run = { status: string; rel_path: string | null };
        const all = (await (await request.get(`/api/v1/scans?library_id=${id}`)).json()) as Run[];
        return all.filter((r) => r.status === "finished" && r.rel_path === folder).length;
      }, { timeout: 40_000 })
      .toBe(runs);
  };

  await scan(1);
  for (const i of numbers) {
    rmSync(file(i));
    writeFileSync(`${file(i)}.locked`, Buffer.from([0x9d, 0, 1, i, 200, 17, 3]));
  }
  await scan(2);

  await page.goto("/#/health");
  await page.getByRole("button", { name: "Check now" }).click();
  const said = page.getByText(`25 files in Sample/${folder} now end in .locked`);
  await expect(async () => {
    if (!(await said.isVisible())) await page.getByRole("button", { name: "Check now" }).click();
    await expect(said).toBeVisible({ timeout: 4000 });
  }).toPass({ timeout: 40_000 });
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/changes.png` });

  await page.getByRole("button", { name: /^Mark as checked: 25 files/ }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Mark as checked" }).click();
  await expect(said).toHaveCount(0, { timeout: 15_000 });
});
