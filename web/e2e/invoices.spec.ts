import { expect, test, type Page } from "@playwright/test";

// The invoice list (S-8.1). `make e2e` seeds the E2E user with three invoices from
// "E2E Corner Shop" (app.cli E2E_INVOICES): E2E-1 grocery 42.50, E2E-2 dining 118.00 (needs
// review), E2E-3 grocery 7.25. Other specs may add invoices, so each check searches for the shop.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const SHOP = "E2E Corner Shop";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(USER_EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible();
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

test("lists, searches, filters and sorts invoices", async ({ page }) => {
  await signIn(page);
  await page.goto("/invoices");
  await expect(page.getByRole("heading", { name: "Invoices" })).toBeVisible();
  await expect(page.getByTestId("needs-review-badge")).toBeVisible();

  const rows = page.getByTestId("invoice-row");
  await page.getByLabel("Search").fill("corner shop");
  await expect(page).toHaveURL(/q=corner\+shop/);
  await expect(rows).toHaveCount(3);
  // Newest first.
  await expect(rows.first()).toContainText("E2E-3");
  await expect(rows.first()).toContainText("AED 7.25");
  await expect(rows.first()).toContainText(SHOP);

  // Filters combine with the search.
  await page.getByLabel("Category").selectOption("grocery");
  await expect(rows).toHaveCount(2);
  await page.getByLabel("Status").selectOption("needs_review");
  await expect(page.getByText("No invoices match these filters.")).toBeVisible();
  await page.getByLabel("Category").selectOption("");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("E2E-2");
  await expect(rows.first()).toContainText("Needs review");

  // Sorting by total, largest first.
  await page.getByRole("button", { name: "Clear filters" }).click();
  await expect(page).not.toHaveURL(/q=/);
  await page.getByLabel("Search").fill("corner shop");
  await expect(page).toHaveURL(/q=corner\+shop/);
  await expect(rows).toHaveCount(3);
  await page.getByRole("button", { name: "Total" }).click();
  await expect(page).toHaveURL(/sort=total/);
  await expect(rows.first()).toContainText("AED 118.00");
  await expect(rows.last()).toContainText("AED 7.25");

  // The filtered list survives a reload.
  await page.reload();
  await expect(page.getByLabel("Search")).toHaveValue("corner shop");
  await expect(rows.first()).toContainText("AED 118.00");
});
