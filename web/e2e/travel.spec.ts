import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Travel (S-34.20). `make e2e` seeds two travel records: an IndiGo itinerary from 2019 for Asha
// and Ravi Example (Mumbai → Goa and back), and a 2024 Emirates boarding pass for Asha (Dubai →
// London). The test only reads, so both projects share them.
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

test("the Travel page shows the flights by year and filters by traveller", async ({ page }) => {
  await signIn(page, USER_EMAIL);
  await page.goto("/travel");
  await expect(page.getByRole("heading", { name: "Travel", level: 1 })).toBeVisible();

  const years = page.getByTestId("travel-year");
  await expect(years).toHaveCount(2);
  await expect(years.nth(0).getByRole("heading")).toContainText("2024");
  await expect(years.nth(1).getByRole("heading")).toContainText("2019 · 2 flights");
  const totals = page.getByTestId("travel-totals");
  await expect(totals).toContainText("Flights3");
  await expect(totals).toContainText("Countries3");

  const dubai = years.nth(0).getByTestId("flight-row");
  await expect(dubai).toContainText("Dubai DXB → London LHR");
  await expect(dubai).toContainText("Emirates · EK 1");
  await expect(dubai).toContainText("Asha Example");
  await dubai.click();
  await expect(page.getByTestId("flight-detail")).toContainText("e2e-seed-travel-2.png");

  await page.getByLabel("Traveller").selectOption("Ravi Example");
  await expect(years).toHaveCount(1);
  await expect(years.first().getByRole("heading")).toContainText("2019");
  const goa = years.first().getByTestId("flight-row");
  await expect(goa).toHaveCount(2);
  await expect(goa.first()).toContainText("Goa GOI → Mumbai BOM");
  await expect(goa.first()).toContainText("IndiGo · 6E 346");
  await expect(totals).toContainText("Flights2");
});
