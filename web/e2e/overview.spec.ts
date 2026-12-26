import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Overview filters (S-34.4). `make e2e` seeds June 2025, a month no other test touches, with
// "E2E Filters Card ••9292" (Groceries AED 80, Other AED 45) and "E2E Filters Bank ••9393" (Fuel and
// transport AED 30): AED 155 in all. The test only reads, so both projects can run it at once.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const JUNE = "/overview?from=2025-06-01&to=2025-06-30";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page, email: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

test("leaving out an account and a category changes the Overview and survives a reload", async ({
  page,
}) => {
  await signIn(page, USER_EMAIL);
  await page.goto(JUNE);
  const total = page.getByTestId("card-range");
  const categories = page.getByTestId("categories");
  const paidFrom = page.getByTestId("paid-from");
  await expect(total).toContainText("AED 155.00");
  await expect(categories).toContainText("Groceries");
  await expect(paidFrom).toContainText("E2E Filters Bank ••9393");

  await page.getByRole("button", { name: "Filters" }).click();
  const sheet = page.getByRole("dialog", { name: "What to count" });
  await expect(sheet).toBeVisible();

  // An account: its AED 30 of fuel goes, from the totals, the chart and "Paid from".
  const bank = sheet.getByTestId("filter-account").filter({ hasText: "E2E Filters Bank" });
  await bank.getByRole("checkbox").uncheck();
  await expect(total).toContainText("AED 125.00");
  await expect(page).toHaveURL(/no-account=/);

  // A category: Groceries' AED 80 goes too.
  const groceries = sheet.getByTestId("filter-category").filter({ hasText: /^Groceries$/ });
  await groceries.getByRole("checkbox").uncheck();
  await expect(total).toContainText("AED 45.00");
  await expect(page).toHaveURL(/no-category=/);
  // Its sub-categories are left out with it.
  const dairy = sheet.getByTestId("filter-category").filter({ hasText: /^Dairy$/ });
  await expect(dairy.getByRole("checkbox")).not.toBeChecked();
  await expect(dairy.getByRole("checkbox")).toBeDisabled();

  await sheet.getByRole("button", { name: "Done" }).click();
  await expect(sheet).toHaveCount(0);
  await expect(categories).not.toContainText("Groceries");
  await expect(categories).not.toContainText("Fuel and transport");
  await expect(categories).toContainText("Other");
  await expect(paidFrom).not.toContainText("E2E Filters Bank");
  const chips = page.getByTestId("filter-chip");
  await expect(chips).toHaveText(["1 account left out", "1 category left out"]);

  // A reload keeps the filters and the figures.
  await page.reload();
  await expect(total).toContainText("AED 45.00");
  await expect(chips).toHaveText(["1 account left out", "1 category left out"]);
  await expect(categories).not.toContainText("Groceries");

  // Clear filters brings everything back.
  await page.getByTestId("overview-filters").getByRole("button", { name: "Clear filters" }).click();
  await expect(total).toContainText("AED 155.00");
  await expect(chips).toHaveCount(0);
  await expect(page).not.toHaveURL(/no-/);
  await expect(categories).toContainText("Groceries");
});
