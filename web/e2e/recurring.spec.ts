import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// The Recurring tab (S-34.16). `make e2e` seeds four "E2E Noon Grocery" orders over the last 100
// days, at uneven gaps: tomatoes as "Tomatoes - 1 kg" and "Tomato 1kg" (5 kg, AED 31.50 in all,
// under Groceries > Produce) and diapers on three of the days (4 packs, AED 356.00, under
// Groceries > Household). The test only reads, so both projects can run it at once.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(USER_EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

test("shows the numbers, the category chart and the products, and a category filters them", async ({
  page,
}) => {
  await signIn(page);
  await page.goto("/recurring");

  // Headline numbers.
  await expect(page.getByTestId("card-this-month")).toContainText("AED");
  await expect(page.getByTestId("card-average")).toBeVisible();
  await expect(page.getByTestId("card-share")).toContainText("%");

  // The category chart, with Groceries among the top-level categories.
  const categories = page.getByTestId("categories");
  await expect(categories.getByTestId("monthly-chart")).toBeVisible();
  const groceries = categories.getByTestId("category-row").filter({ hasText: "Groceries" });
  await expect(groceries).toBeVisible();

  // Both spellings of tomatoes are one product; bought at uneven gaps, they still show.
  const products = page.getByTestId("products");
  const tomato = products.getByTestId("product").filter({ hasText: /Tomato/ });
  await expect(tomato).toHaveCount(1);
  await expect(tomato).toContainText("AED 31.50");
  await expect(products.getByTestId("product").filter({ hasText: "Pampers" })).toContainText(
    "AED 356.00",
  );

  // A click on Groceries lists its sub-categories; one on Produce leaves only the tomatoes.
  await groceries.getByRole("button").click();
  await expect(page).toHaveURL(/category=/);
  const produce = categories.getByTestId("category-row").filter({ hasText: "Produce" });
  await expect(
    categories.getByTestId("category-row").filter({ hasText: "Household" }),
  ).toBeVisible();
  await produce.getByRole("button").click();
  await expect(products.getByTestId("product").filter({ hasText: /Tomato/ })).toHaveCount(1);
  await expect(products.getByTestId("product").filter({ hasText: "Pampers" })).toHaveCount(0);

  // The filter control goes back to everything.
  await page.getByTestId("category-filter").selectOption("");
  await expect(page).not.toHaveURL(/category=/);
  await expect(products.getByTestId("product").filter({ hasText: "Pampers" })).toHaveCount(1);
});
