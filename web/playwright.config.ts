import { defineConfig, devices } from "@playwright/test";

/**
 * End-to-end tests against the running app (`make up`). Run with `make e2e`, which seeds the
 * test users first. E2E_BASE_URL overrides the address.
 */
export default defineConfig({
  testDir: "./e2e",
  globalSetup: "./e2e/global-setup.ts",
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: [["list"]],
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
