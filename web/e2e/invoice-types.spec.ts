import { expect, test, type Page } from "@playwright/test";

// Read-only: the e2e runs against the dev database, where a saved type version can never be
// deleted. Creating, activating and rolling back versions is covered by the API tests
// (api/tests/test_type_admin.py). `make e2e` seeds the admin and the invoice types first.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const ADMIN_EMAIL = "e2e-admin@example.com";
const KEY = "amazon.ae.tax_invoice";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible();
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

test("admin sees the invoice types and opens one", async ({ page }) => {
  await signIn(page);
  await page.goto("/invoice-types");
  await expect(page.getByRole("heading", { name: "Invoice types" })).toBeVisible();
  const row = page.getByTestId("type-row").filter({ hasText: KEY });
  await expect(row).toBeVisible();

  await row.getByRole("link").click();
  await expect(page).toHaveURL(new RegExp(`/invoice-types/${KEY.replaceAll(".", "\\.")}$`));
  await expect(page.getByTestId("type-key")).toHaveText(KEY);
  await expect(page.getByTestId("version-row").filter({ hasText: "Active" })).toHaveCount(1);
  await expect(page.getByLabel("Prompt", { exact: true })).toContainText("{region_rules}");
  await expect(page.getByText("Aliases", { exact: true })).toBeVisible();
  await expect(page.getByText("Test on sample", { exact: true })).toBeVisible();
});
