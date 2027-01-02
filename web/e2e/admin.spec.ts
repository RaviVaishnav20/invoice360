import { expect, test, type Browser, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// The admin is seeded by `python -m app.cli seed-e2e` (run by `make e2e`), which also removes the
// `e2e-temp-…` users that earlier runs created.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const ADMIN_EMAIL = "e2e-admin@example.com";
const TEMP_PASSWORD = "temporary-pass-123";
const OWN_PASSWORD = "my-own-password-456";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page, email: string, password: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

/** A separate browser context: like a private window, with its own cookies. */
async function privateWindow(browser: Browser, viewport: { width: number; height: number }) {
  const context = await browser.newContext({ viewport });
  return { context, page: await context.newPage() };
}

test("admin creates a user, who changes the temporary password; disabling signs them out", async ({
  page,
  browser,
}, info) => {
  const email = `e2e-temp-${info.project.name}-${Date.now()}@example.com`;
  const viewport = page.viewportSize() ?? { width: 1280, height: 720 };

  // 1. As admin, create "Test User".
  await signIn(page, ADMIN_EMAIL, PASSWORD);
  await page.goto("/admin");
  await page.getByRole("button", { name: "New user" }).click();
  const form = page.locator("form");
  await form.getByLabel("Email").fill(email);
  await form.getByLabel("Name", { exact: true }).fill("Test User");
  await form.getByLabel("Temporary password").fill(TEMP_PASSWORD);
  await form.getByRole("button", { name: "Create user" }).click();
  // By its text: in development the Next.js badge ("Compiling…") is a status too.
  await expect(page.getByRole("status").filter({ hasText: "Created Test User" })).toBeVisible();
  const row = page.locator(`[data-testid="user-row"][data-email="${email}"]`);
  await expect(row).toContainText("Temporary password");
  await expect(page.getByTestId("audit-list")).toContainText("created Test User");

  // 2. Sign in as them in a private window; they must choose their own password first.
  const user = await privateWindow(browser, viewport);
  try {
    await signIn(user.page, email, TEMP_PASSWORD);
    await expect(user.page.getByRole("heading", { name: "Choose a new password" })).toBeVisible();
    // The page waits behind it.
    await expect(user.page.getByRole("heading", { name: "Overview", exact: true })).toBeHidden();
    await user.page.getByLabel("Temporary password").fill(TEMP_PASSWORD);
    await user.page.getByLabel("New password", { exact: true }).fill(OWN_PASSWORD);
    await user.page.getByLabel("Repeat new password").fill(OWN_PASSWORD);
    await user.page.getByRole("button", { name: "Change password" }).click();
    await expect(user.page.getByRole("heading", { name: "Choose a new password" })).toBeHidden();
    await expect(user.page.getByRole("heading", { name: "Overview", exact: true })).toBeVisible();

    // They can edit their profile in Settings.
    await user.page.goto("/settings");
    await user.page.getByLabel("Name", { exact: true }).fill("Test User Renamed");
    await user.page.getByLabel("Display currency").selectOption("INR");
    await user.page.getByRole("button", { name: "Save profile" }).click();
    await expect(user.page.getByText("Profile saved.")).toBeVisible();

    // 3. Admin disables them; the private window is signed out on its next action.
    await page.reload();
    await row.getByRole("button", { name: /Actions for/ }).click();
    await page.getByRole("menuitem", { name: "Disable" }).click();
    await expect(row).toContainText("Disabled");
    await expect(page.getByTestId("audit-list")).toContainText("disabled Test User Renamed");

    // A client-side navigation (no full page load) is enough.
    await user.page
      .getByRole("navigation", { name: "Main" })
      .getByRole("link", { name: "Insights" })
      .click();
    await expect(user.page).toHaveURL(/\/sign-in/);
    await user.page.getByLabel("Email").fill(email);
    await user.page.getByLabel("Password").fill(OWN_PASSWORD);
    await user.page.getByRole("button", { name: "Sign in" }).click();
    await expect(user.page.locator("form").getByRole("alert")).toHaveText(
      "This account is disabled. Ask your admin.",
    );
  } finally {
    await user.context.close();
  }
});

test("a user can't open the admin page", async ({ page }) => {
  await signIn(page, "e2e-user@example.com", PASSWORD);
  await page.goto("/admin");
  await expect(page.getByText(/not found|could not be found/i)).toBeVisible();
  await expect(page.getByRole("button", { name: "New user" })).toHaveCount(0);
});
