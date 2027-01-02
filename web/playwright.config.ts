import { defineConfig, devices } from "@playwright/test";

/**
 * End-to-end tests. Run with `make e2e` (infra/e2e.sh), which starts a stack of their own, seeds
 * the test users with a password made up for the run (E2E_PASSWORD) and sets E2E_BASE_URL.
 */
export default defineConfig({
  testDir: "./e2e",
  globalSetup: "./e2e/global-setup.ts",
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  // No retries: a flaky test is fixed, not hidden (S-36.11).
  retries: 0,
  // In CI, failures are also shown on the pull request's changed lines.
  reporter: process.env.CI ? [["list"], ["github"]] : [["list"]],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3000",
    trace: "retain-on-failure",
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] } },
    {
      name: "phone",
      use: { ...devices["Desktop Chrome"], viewport: { width: 380, height: 800 }, hasTouch: true },
    },
  ],
});
