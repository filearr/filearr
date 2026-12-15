import { defineConfig } from "@playwright/test";

// End-to-end tests against a real server (e2e/serve.py says what it needs).
const PORT = process.env.E2E_PORT ?? "8499";
const PYTHON = process.env.E2E_PYTHON ?? "../backend/.venv/bin/python";

export default defineConfig({
  testDir: "e2e",
  outputDir: "e2e/.results",
  globalSetup: "./e2e/login.ts",
  workers: process.env.CI ? 2 : 4,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["github"]] : "list",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    storageState: "e2e/.state/admin.json",
    serviceWorkers: "block",
    trace: "retain-on-failure",
  },
  webServer: {
    command: `${PYTHON} e2e/serve.py`,
    url: `http://127.0.0.1:${PORT}/api/v1/auth/status`,
    timeout: 120_000,
    reuseExistingServer: !process.env.CI,
    stdout: "ignore",
    stderr: "ignore",
  },
});
