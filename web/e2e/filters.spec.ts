import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Filters on a phone (S-35.8): at 380px one "Filters" button takes the place of the filter fields;
// the search stays in view, and the button says how many filters are on. Read only.

const PASSWORD = process.env.E2E_PASSWORD ?? "";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page) {
  await page.goto("/");
  await expect(page).toHaveURL(/\/sign-in/);
  await page.getByLabel("Email").fill("e2e-user@example.com");
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

// [path, a filter field's label, a value for it, whether the page has a search box]
const PAGES: [string, string, string, boolean][] = [
  ["/overview", "Country", "AE", false],
  ["/invoices", "Status", "needs_review", true],
  ["/accounts/transactions", "Invoice", "excluded", true],
  ["/assets", "Category", "", true],
];

test("at 380px one Filters button replaces the filter fields", async ({ page }, info) => {
  test.skip(info.project.name !== "phone", "phone only");
  await signIn(page);
  for (const [path, label, value, searches] of PAGES) {
    await page.goto(path);
    await expect(page.getByRole("main").getByRole("heading", { level: 1 })).toBeVisible();
    const main = page.getByRole("main");
    // By CSS: while the panel is open the page behind it is hidden from role queries.
    const button = page.locator('main [data-testid="filters-button"]');
    await expect(button, path).toHaveCount(1);
    await expect(button, path).toBeVisible();
    // No date or choice field shows on the page itself; the search does.
    await expect(main.locator('input[type="date"]').filter({ visible: true }), path).toHaveCount(0);
    await expect(main.locator("select").filter({ visible: true }), path).toHaveCount(0);
    if (searches) await expect(main.getByRole("searchbox"), path).toBeVisible();

    // The button opens the fields.
    await button.click();
    const panel = page.getByRole("dialog");
    await expect(panel.getByLabel(label, { exact: true }), path).toBeVisible();
    if (value) {
      await panel.getByLabel(label, { exact: true }).selectOption(value);
      await expect(button.getByTestId("filters-count"), path).toHaveText("1");
    }
    await page.keyboard.press("Escape");
    await expect(panel).toHaveCount(0);
  }
});
