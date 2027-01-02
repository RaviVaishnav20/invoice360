import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";
import { closeFilters, filterFields } from "./filters";

// Assets filters and sortable tables (S-34.13). `make e2e` seeds the E2E user with three items
// from "E2E Gadget Shop" (app.cli E2E_ASSETS): Apple MacBook Air AED 4,999, Sony Bravia
// AED 2,600 and Philips HD9350 AED 150, and 52 invoices from "E2E Paging Shop" of AED 1.00 to
// AED 52.00 (E2E_PAGING_*), more than one page of the Invoices tab. Nothing here changes them.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const GADGETS = "E2E Gadget Shop";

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

test("filters the Assets tab, and sorts it by price", async ({ page }, testInfo) => {
  const phone = testInfo.project.name !== "desktop";
  await signIn(page);
  await page.goto("/assets");
  await expect(page.getByRole("heading", { name: "Assets and warranties" })).toBeVisible();
  // Phones show a card per item; wider screens a table.
  const items = page.getByTestId(phone ? "asset-card" : "asset-row");

  await (await filterFields(page)).getByLabel("Shop").selectOption(GADGETS);
  await expect(page).toHaveURL(/shop=E2E\+Gadget\+Shop/);
  await closeFilters(page);
  await expect(items).toHaveCount(3);

  // A search for a brand narrows the list.
  await page.getByLabel("Search").fill("sony");
  await expect(page).toHaveURL(/q=sony/);
  await expect(items).toHaveCount(1);
  await expect(items.first()).toContainText("Television");

  // A price range, in AED.
  await page.getByLabel("Search").fill("");
  await expect(page).not.toHaveURL(/q=/);
  await expect(items).toHaveCount(3);
  let fields = await filterFields(page);
  await fields.getByLabel("Price from (AED)").fill("200");
  await fields.getByLabel("Price to (AED)").fill("3000");
  await fields.getByLabel("Price to (AED)").press("Enter");
  await expect(page).toHaveURL(/min=200&max=3000/);
  await closeFilters(page);
  await expect(items).toHaveCount(1);
  await expect(items.first()).toContainText("AED 2,600.00");

  await page.getByRole("button", { name: "Clear filters" }).click();
  await expect(page).not.toHaveURL(/shop=|min=|max=/);
  fields = await filterFields(page);
  await expect(fields.getByLabel("Price from (AED)")).toHaveValue("");
  await fields.getByLabel("Shop").selectOption(GADGETS);
  await closeFilters(page);
  await expect(items).toHaveCount(3);

  test.skip(phone, "column headers show on wider screens only");
  // Price: low to high, then high to low, then the list's own order again.
  const price = page.getByRole("columnheader", { name: "Price" });
  await price.getByRole("button").click();
  await expect(page).toHaveURL(/sort=price&order=asc/);
  await expect(price).toHaveAttribute("aria-sort", "ascending");
  await expect(items.first()).toContainText("Kettle");
  await price.getByRole("button").click();
  await expect(page).toHaveURL(/sort=price&order=desc/);
  await expect(price).toHaveAttribute("aria-sort", "descending");
  await expect(items.first()).toContainText("Laptop");
  await expect(items.last()).toContainText("Kettle");

  // The filters and the sort survive a reload.
  await page.reload();
  await expect(items).toHaveCount(3);
  await expect(items.first()).toContainText("Laptop");

  await price.getByRole("button").click();
  await expect(page).not.toHaveURL(/sort=/);
  await expect(price).toHaveAttribute("aria-sort", "none");
  // The default order is newest bought first.
  await expect(items.first()).toContainText("Kettle");

  // Bought: old to new.
  await page.getByRole("button", { name: "Bought" }).click();
  await expect(items.first()).toContainText("Laptop");
  await expect(items.last()).toContainText("Kettle");
});

test("sorts the Invoices tab across pages", async ({ page }, testInfo) => {
  await signIn(page);
  await page.goto("/invoices?q=paging+shop");
  const rows = page.getByTestId("invoice-row").filter({ visible: true });
  await expect(rows).toHaveCount(50);

  // Phones sort from a list, as they have no column headers (S-35.7).
  const phone = testInfo.project.name === "phone";
  const sortBy = async (choice: "total:asc" | "total:desc") => {
    if (phone) {
      await (await filterFields(page)).getByLabel("Sort").selectOption(choice);
      await closeFilters(page);
    } else await page.getByRole("button", { name: "Total" }).click();
  };
  await sortBy("total:asc");
  await expect(page).toHaveURL(/sort=total&order=asc/);
  await expect(rows.first()).toContainText("AED 1.00");
  await sortBy("total:desc");
  await expect(page).toHaveURL(/sort=total&order=desc/);
  await expect(rows.first()).toContainText("AED 52.00");
  await expect(rows.last()).toContainText("AED 3.00");

  // Page 2 carries on down from where page 1 stopped.
  await page.getByRole("button", { name: "Next", exact: true }).click();
  await expect(page).toHaveURL(/page=2/);
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toContainText("AED 2.00");
  await expect(rows.last()).toContainText("AED 1.00");
});

// A right-aligned head (Total) lines up with the others (S-35.8).
test("every column head of the Invoices table sits on one line", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "column headers show on wider screens only");
  await signIn(page);
  await page.goto("/invoices?q=paging+shop");
  await expect(page.getByTestId("invoice-row").filter({ visible: true })).toHaveCount(50);
  const tops = await page.evaluate(() =>
    Array.from(document.querySelectorAll("thead th button")).map((button) => {
      const text = document.createRange();
      text.selectNodeContents(button.firstChild as Node);
      return Math.round(text.getBoundingClientRect().top);
    }),
  );
  expect(tops.length).toBeGreaterThan(3);
  expect(new Set(tops).size).toBe(1);
});
