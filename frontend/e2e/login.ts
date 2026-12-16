import { request, type FullConfig } from "@playwright/test";

/** Sign in once per role; the tests start from the saved session. */
export default async function login(config: FullConfig) {
  const { baseURL } = config.projects[0].use;
  for (const username of ["admin", "member", "viewer"]) {
    const ctx = await request.newContext({ baseURL });
    const r = await ctx.post("/api/v1/auth/login", {
      data: { username, password: "e2e-password-1" },
      headers: { Origin: baseURL! },
    });
    if (!r.ok()) throw new Error(`sign-in as ${username} failed: ${r.status()} ${await r.text()}`);
    await ctx.storageState({ path: `e2e/.state/${username}.json` });
    await ctx.dispose();
  }
}
