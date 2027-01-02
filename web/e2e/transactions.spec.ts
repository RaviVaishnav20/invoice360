import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";
import { closeFilters, filterFields } from "./filters";

// The transactions list and reclassifying (S-29.3). `make e2e` seeds "E2E Current ••9191" with a
// salary and an AED 600 own transfer per project ("E2E TRANSFER DESKTOP" / "E2E TRANSFER PHONE"),
// so the desktop and phone runs each change their own row. The test puts it back at the end.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const ADMIN_EMAIL = "e2e-admin@example.com";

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

test("a user finds a transfer and reclassifies it as sent to others", async ({
  page,
}, testInfo) => {
  const name = `E2E TRANSFER ${testInfo.project.name.toUpperCase()}`;
  await signIn(page, USER_EMAIL);
  await page.goto("/accounts");
  await page.getByRole("link", { name: "Transactions" }).click();
  await expect(page.getByRole("heading", { name: "Transactions" })).toBeVisible();

  // Filters: only what's left out, then a search.
  await (await filterFields(page)).getByLabel("Invoice").selectOption("excluded");
  await expect(page).toHaveURL(/match=excluded/);
  await closeFilters(page);
  await page.getByLabel("Search").fill(name);
  // A table on wide screens, a card list on phones: only one of them shows.
  const rows = page.getByTestId("txn-row").filter({ visible: true });
  const row = rows.filter({ hasText: name });
  await expect(row).toHaveCount(1);
  await expect(rows).toHaveCount(1);
  await expect(row).toContainText("Own transfer");
  await expect(row).toContainText("Not counted: between your own accounts");
  await expect(row).toContainText("AED 600.00");

  await row.getByTestId("txn-link").click();
  // The list stays mounted (hidden) after a client navigation: look inside the detail only.
  const detail = page.getByTestId("txn-detail");
  await expect(detail.getByRole("heading", { name })).toBeVisible();
  await expect(detail.getByTestId("txn-raw")).toHaveText(name);

  // Reclassify: sent to others counts as spending at once.
  const card = detail.getByTestId("reclassify");
  await card.getByLabel("What it is").selectOption("sent_to_others");
  await card.getByRole("button", { name: "Save" }).click();
  await expect(card.getByRole("status")).toContainText("Saved");
  const status = detail.getByTestId("txn-status");
  await expect(status).toContainText("Sent to others");
  await expect(status).toContainText("Transfers to others");
  await expect(status).toContainText("Spending");
  await expect(detail.getByTestId("match-chip")).toHaveText("No invoice");
  // Money sent to someone offers a payee rule, not a merchant one.
  await expect(detail.getByTestId("rule")).toContainText("Who they are");

  // Back to the same filtered list: it's no longer left out.
  await detail.getByRole("link", { name: "Transactions" }).click();
  await expect(page).toHaveURL(/match=excluded/);
  await expect(
    page.getByText("No transactions match these filters.").filter({ visible: true }),
  ).toBeVisible();

  // Put it back for the next run.
  await page.goto(`/accounts/transactions?q=${encodeURIComponent(name)}`);
  await page
    .getByTestId("txn-row")
    .filter({ visible: true, hasText: name })
    .getByTestId("txn-link")
    .click();
  const again = page.getByTestId("txn-detail").getByTestId("reclassify");
  await again.getByLabel("What it is").selectOption("own_transfer");
  await again.getByRole("button", { name: "Save" }).click();
  await expect(page.getByTestId("txn-detail").getByTestId("txn-status")).toContainText(
    "Not counted",
  );
});

test("the admin's view-as can't open transactions", async ({ page }) => {
  await signIn(page, ADMIN_EMAIL);
  await page.goto("/admin");
  await page.getByRole("button", { name: "View as E2E user", exact: true }).click();
  await expect(page).toHaveURL(/\/overview$/);
  expect((await page.request.get("/api/transactions")).status()).toBe(403);
  await page.goto("/accounts/transactions");
  await expect(page).toHaveURL(/\/overview$/);
  await page.getByTestId("view-as-banner").getByRole("button", { name: "Exit" }).click();
  await expect(page).toHaveURL(/\/admin$/);
});
