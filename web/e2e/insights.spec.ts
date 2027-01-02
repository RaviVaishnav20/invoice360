import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Insights is a one-screen report that doesn't repeat the Overview (S-34.17). The month each
// project reads is the one `make e2e` seeds for the Overview rows (S-34.9): two invoices with no
// merchant and no category, on the 11th and 12th. This test only reads them.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const MONTHS: Record<string, { query: string; cell: string }> = {
  // 11 March 2025 is a Tuesday, 11 April 2025 a Friday.
  desktop: { query: "from=2025-03-01&to=2025-03-31", cell: "Tuesdays, days 8–14" },
  phone: { query: "from=2025-04-01&to=2025-04-30", cell: "Fridays, days 8–14" },
};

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

/** The titles and test ids of a page's panels and tiles. */
async function panels(page: Page): Promise<{ titles: string[]; ids: string[] }> {
  const main = page.locator("main");
  const titles = await main.locator("section > h2").allInnerTexts();
  const ids = await main
    .locator("section[data-testid], [data-testid^='card-'], [data-testid^='kpi']")
    .evaluateAll((nodes) => nodes.map((n) => n.getAttribute("data-testid") ?? ""));
  return { titles: titles.map((t) => t.split("\n")[0].trim()), ids };
}

test("Insights repeats nothing from the Overview", async ({ page }) => {
  await signIn(page);
  await page.goto("/overview");
  await expect(page.getByTestId("categories")).toBeVisible();
  const overview = await panels(page);

  await page.goto("/insights");
  await expect(page.getByTestId("kpis")).toBeVisible();
  await expect(page.getByTestId("trips")).toBeVisible();
  const insights = await panels(page);

  expect(insights.titles).toEqual(
    expect.arrayContaining([
      "Change by category",
      "When you spend",
      "Dining",
      "Platforms",
      "Tax paid",
      "Trips",
    ]),
  );
  expect(insights.titles.filter((t) => overview.titles.includes(t))).toEqual([]);
  expect(insights.ids.filter((id) => overview.ids.includes(id))).toEqual([]);
  await expect(page.getByText("Top merchants")).toHaveCount(0);
});

test("Insights fits one laptop screen", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "Phones stack the panels and scroll.");
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page);
  await page.goto("/insights");
  await expect(page.getByTestId("heatmap")).toBeVisible();
  await expect(page.getByTestId("trips").getByText("Loading…")).toHaveCount(0);
  const { scroll, height } = await page.evaluate(() => ({
    scroll: document.documentElement.scrollHeight,
    height: window.innerHeight,
  }));
  expect(scroll).toBeLessThanOrEqual(height + 1);
});

test("A heatmap cell and a category change open their invoices", async ({ page }, testInfo) => {
  const month = MONTHS[testInfo.project.name];
  await signIn(page);
  await page.goto(`/insights?${month.query}`);

  const heatmap = page.getByTestId("heatmap");
  await heatmap.getByRole("link", { name: new RegExp(`^${month.cell}: AED`) }).click();
  await expect(page).toHaveURL(/\/invoices\?behind=when%3A\d%3A2/);
  await expect(page.getByTestId("behind-chip")).toContainText(`When: ${month.cell}`);
  const project = testInfo.project.name.toUpperCase();
  await expect(
    page.getByTestId("invoice-row").filter({ hasText: `E2E-U-${project}-1`, visible: true }),
  ).toHaveCount(1);

  await page.goto(`/insights?${month.query}`);
  const change = page.getByTestId("category-change");
  if (testInfo.project.name === "desktop") {
    // February 2025 has no spending: nothing to compare against, said once (S-35.6).
    await expect(page.getByTestId("compared-with")).toHaveText("No earlier data to compare");
    await expect(page.getByTestId("kpis")).toBeVisible();
    await expect(page.getByTestId("kpis").getByText("New", { exact: true })).toHaveCount(0);
    await expect(change).toHaveCount(0);
    return;
  }
  // April against March: the change by category opens its invoices.
  await change.getByRole("link", { name: /^Uncategorised: / }).click();
  await expect(page).toHaveURL(/\/invoices\?behind=category%3Anone/);
  await expect(page.getByTestId("behind-chip")).toContainText("Category: Uncategorised");
});

test("Tax paid in short opens its month by month page", async ({ page }) => {
  await signIn(page);
  await page.goto("/insights");
  await page.getByTestId("tax-see-all").click();
  await expect(page).toHaveURL(/\/insights\/tax$/);
  await expect(page.getByRole("heading", { name: "Tax paid" }).first()).toBeVisible();
  await expect(page.getByTestId("tax")).toBeVisible();
  await page.getByTestId("back-link").click();
  await expect(page).toHaveURL(/\/insights$/);
});
