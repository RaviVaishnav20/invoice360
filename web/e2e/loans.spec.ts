import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Loans (S-34.19). `make e2e` seeds a bank statement with two Mashreq loans that loan detection
// finds: a personal loan still being paid (••6666: 30,000 lent, four EMIs of 1,350) and a car loan
// settled with a foreclosure payment (••8888). The test only reads, so both projects share them.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";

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

test("the Loans page lists the active loan and the closed one", async ({ page }) => {
  await signIn(page, USER_EMAIL);
  await page.goto("/accounts");
  await page.getByRole("link", { name: "Loans", exact: true }).click();
  await expect(page).toHaveURL(/\/accounts\/loans$/);
  await expect(page.getByRole("heading", { name: "Loans", level: 1 })).toBeVisible();

  const active = page.getByRole("list", { name: "Active loans" }).getByTestId("loan");
  const personal = active.filter({ hasText: "Mashreq ••6666" });
  await expect(personal).toHaveCount(1);
  await expect(personal).toContainText("Personal loan");
  await expect(personal).toContainText("AED 5,400.00"); // paid: 4 EMIs of 1,350
  await expect(personal).toContainText("AED 24,600.00"); // left of 30,000, before interest
  await expect(personal).toContainText("AED 1,350.00");
  await expect(personal).toContainText("5 Oct 2024"); // the next payment
  await expect(personal.getByTestId("loan-chart")).toBeVisible();

  const closed = page.getByRole("list", { name: "Closed loans" }).getByTestId("closed-loan");
  const car = closed.filter({ hasText: "Mashreq ••8888" });
  await expect(car).toHaveCount(1);
  await expect(car).toContainText("Car loan · Settled · 20 Jul 2024");
  await expect(active.filter({ hasText: "••8888" })).toHaveCount(0);
});
