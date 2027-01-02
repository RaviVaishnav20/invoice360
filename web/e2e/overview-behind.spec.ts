import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// The Overview's rows open the invoices behind them (S-34.9). `make e2e` seeds, per project, a
// month with two invoices whose merchant is unknown, AED 20 and AED 35 (E2E-U-<PROJECT>-1 and -2):
// March 2025 for desktop, April 2025 for phone. Each project changes only its own month.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const MONTHS: Record<string, string> = {
  desktop: "from=2025-03-01&to=2025-03-31",
  phone: "from=2025-04-01&to=2025-04-30",
};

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

test("Unknown merchant opens only those invoices, and fixing one moves its amount", async ({
  page,
}, testInfo) => {
  const project = testInfo.project.name;
  const shop = `E2E Behind Shop ${project}`;
  await signIn(page, USER_EMAIL);
  await page.goto(`/overview?${MONTHS[project]}`);

  const merchants = page.getByTestId("merchants");
  const unknown = merchants.getByRole("link", { name: /^Unknown merchant/ });
  await expect(unknown).toContainText("Unknown merchant · 2 to fix");
  await expect(unknown).toContainText("AED 55.00");

  await unknown.click();
  await expect(page).toHaveURL(/\/invoices\?behind=merchant%3Aunknown/);
  await expect(page.getByTestId("behind-chip")).toContainText("Merchant: Unknown");
  const rows = page.getByTestId("invoice-row").filter({ visible: true });
  await expect(rows).toHaveCount(2);
  await expect(rows.filter({ hasText: `E2E-U-${project.toUpperCase()}-1` })).toHaveCount(1);
  await expect(rows.filter({ hasText: `E2E-U-${project.toUpperCase()}-2` })).toHaveCount(1);

  // Fix the AED 35 one: give it a merchant.
  await rows
    .filter({ hasText: `E2E-U-${project.toUpperCase()}-2` })
    .getByTestId("invoice-link")
    .click();
  await expect(page).toHaveURL(/\/invoices\/[0-9a-f-]+\?from=/);
  // A processed invoice opens to read (S-35.7): Edit opens the form.
  await page.getByTestId("invoice-edit").click();
  const form = page.getByTestId("invoice-form");
  await form.getByRole("textbox", { name: "Merchant", exact: true }).fill(shop);
  await page.getByTestId("invoice-save").click();
  await expect(page.getByTestId("invoice-title")).toHaveText(shop);

  // Back on the list behind the row, only the other one is left.
  await page.getByRole("link", { name: "Back to invoices" }).click();
  await expect(page.getByTestId("behind-chip")).toContainText("Merchant: Unknown");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText(`E2E-U-${project.toUpperCase()}-1`);

  // The Overview moved its AED 35 to the merchant.
  await page.goto(`/overview?${MONTHS[project]}`);
  await expect(unknown).toContainText("Unknown merchant · 1 to fix");
  await expect(unknown).toContainText("AED 20.00");
  const fixed = merchants.getByRole("link", { name: new RegExp(`^${shop}`) });
  await expect(fixed).toContainText("AED 35.00");
  await expect(fixed).not.toContainText("to fix");

  // Clearing the chip shows the whole list again.
  await unknown.click();
  await page.getByRole("button", { name: "Clear Merchant: Unknown" }).click();
  await expect(page.getByTestId("behind")).toHaveCount(0);
  await expect(page).not.toHaveURL(/behind=/);
});
