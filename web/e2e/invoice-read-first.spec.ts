import { expect, test, type Locator, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Invoice page to read first, and invoice cards on phones (S-35.7). Uses seeds other specs also
// read: "E2E Noon Grocery" orders with line items (one with a long diapers description), and per
// project a paging invoice to edit (E2E-P40 desktop, E2E-P41 phone; the sorting test reads only
// their totals, and the new date stays in 2024, before the upload: a later one is "in the future").
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const EDITED = { desktop: "E2E-P40", phone: "E2E-P41" } as Record<string, string>;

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

/** The page and every box inside `within` that can scroll sideways but has more than fits. */
async function sidewaysScrollers(page: Page, within: Locator): Promise<string[]> {
  const inner = await within.evaluate((root) =>
    [root, ...root.querySelectorAll("*")].flatMap((el) => {
      const style = getComputedStyle(el);
      const scrolls = style.overflowX === "auto" || style.overflowX === "scroll";
      if (!scrolls || el.scrollWidth <= el.clientWidth + 1) return [];
      const id = el.getAttribute("data-testid") ?? el.getAttribute("aria-label") ?? "";
      return [`${el.tagName.toLowerCase()}${id ? `[${id}]` : ""}`];
    }),
  );
  const pageWide = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth + 1,
  );
  return pageWide ? ["page", ...inner] : inner;
}

async function openNewestNoon(page: Page) {
  await page.goto("/invoices?q=noon+grocery");
  const rows = page.getByTestId("invoice-row").filter({ visible: true });
  await expect(rows).toHaveCount(4);
  await rows.first().getByTestId("invoice-link").click();
  await expect(page).toHaveURL(/\/invoices\/[0-9a-f-]+\?from=/);
  await expect(page.getByTestId("invoice-title")).toHaveText("E2E Noon Grocery");
  await expect(page.getByTestId("line-item")).toHaveCount(2);
}

test("on a phone, invoices are cards and nothing scrolls sideways", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "phone", "phone layout only");
  await signIn(page);
  await page.goto("/invoices");
  const main = page.locator("main");
  const cards = page.getByTestId("invoice-cards").getByTestId("invoice-row");
  await expect(cards.first()).toBeVisible();
  // The table is for wider screens.
  await expect(page.locator("table")).toBeHidden();
  const count = await cards.count();
  for (let i = 0; i < count; i += 1) {
    const card = cards.nth(i);
    await expect(card.getByTestId("status-chip")).toBeVisible();
    await expect(card).toContainText(/AED [\d,]+\.\d\d|—/);
  }
  expect(await sidewaysScrollers(page, main)).toEqual([]);

  // An invoice: merchant and total on the first screen, above the document.
  await openNewestNoon(page);
  const title = await page.getByTestId("invoice-title").boundingBox();
  const total = await page.getByTestId("invoice-total").boundingBox();
  const doc = await page.getByRole("region", { name: "Document" }).boundingBox();
  const height = page.viewportSize()?.height ?? 0;
  expect(title && total && doc).toBeTruthy();
  expect(total!.y + total!.height).toBeLessThanOrEqual(height);
  expect(title!.y).toBeLessThan(doc!.y);
  expect(total!.y).toBeLessThan(doc!.y);
  expect(await sidewaysScrollers(page, main)).toEqual([]);

  // Editing fits too: each item is a card.
  await page.getByTestId("invoice-edit").click();
  await expect(page.getByTestId("line-row")).toHaveCount(2);
  expect(await sidewaysScrollers(page, main)).toEqual([]);
});

test("on a laptop, line items fit without scrolling sideways", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "laptop layout only");
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page);
  await openNewestNoon(page);
  const main = page.locator("main");
  expect(await sidewaysScrollers(page, main)).toEqual([]);
  // Category included.
  await expect(page.getByTestId("line-item").first()).toContainText(/Produce|Household/);

  await page.getByTestId("invoice-edit").click();
  await expect(page.getByTestId("line-row")).toHaveCount(2);
  await expect(page.getByTestId("line-category").first()).toBeVisible();
  expect(await sidewaysScrollers(page, main)).toEqual([]);
  for (const row of await page.getByTestId("line-row").all()) {
    const box = await row.boundingBox();
    const form = await page.getByTestId("invoice-form").boundingBox();
    expect(box!.x + box!.width).toBeLessThanOrEqual(form!.x + form!.width + 1);
  }

  // Cancel goes back to reading.
  await page.getByTestId("invoice-cancel").click();
  await expect(page.getByTestId("invoice-form")).toHaveCount(0);
  await expect(page.getByTestId("invoice-reading")).toBeVisible();
});

test("a processed invoice opens to read, and Edit changes its date", async ({ page }, testInfo) => {
  const mine = EDITED[testInfo.project.name];
  await signIn(page);
  await page.goto(`/invoices?q=${mine}`);
  const rows = page.getByTestId("invoice-row").filter({ visible: true });
  await expect(rows).toHaveCount(1);
  await rows.first().getByTestId("invoice-link").click();
  await expect(page.getByTestId("invoice-title")).toHaveText("E2E Paging Shop");

  // Reading: no inputs at all until Edit is pressed.
  const reading = page.getByTestId("invoice-reading");
  await expect(reading).toBeVisible();
  await expect(reading).toContainText(mine);
  const invoice = page.locator("[data-testid=invoice-heading], [data-testid=invoice-reading]");
  await expect(invoice.locator("input, select, textarea")).toHaveCount(0);
  await expect(page.getByTestId("invoice-form")).toHaveCount(0);

  // "Paid with" and "Add to a trip" come after the invoice.
  const after = page.getByRole("region", { name: "Payment and trip" });
  const readBox = await reading.boundingBox();
  const afterBox = await after.boundingBox();
  expect(afterBox!.y).toBeGreaterThan(readBox!.y + readBox!.height - 1);

  await page.getByTestId("invoice-edit").click();
  const date = page.getByLabel("Date", { exact: true });
  await expect(date).toBeVisible();
  await expect(page.getByTestId("invoice-edit")).toHaveCount(0);
  await date.fill("2024-01-15");
  await page.getByTestId("invoice-save").click();

  // Saved: back to reading, with the new date.
  await expect(page.getByRole("status").filter({ hasText: /^Saved\.$/ })).toBeVisible();
  await expect(page.getByTestId("invoice-form")).toHaveCount(0);
  await expect(page.getByTestId("invoice-date")).toHaveText("15 Jan 2024");
  await page.reload();
  await expect(page.getByTestId("invoice-date")).toHaveText("15 Jan 2024");
});
