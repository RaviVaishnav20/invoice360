import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Travel (S-34.20, S-34.35). `make e2e` seeds four travel records: an IndiGo itinerary from 2019
// for Asha and Ravi Example (Mumbai → Goa and back), a 2024 Emirates boarding pass for Asha (Dubai
// → London), a 2022 train ticket (New Delhi → Jaipur) and a 2023 bus ticket (Dubai → Abu Dhabi),
// both for Asha. Only the first flight to Goa has a price (S-34.36): AED 1,000.01 for the two of
// them. The tests only read, so both projects share them.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

// A filter by its exact label: "Year" is also in "Journeys by year", "Traveller" in "By traveller".
const filter = (page: Page, label: string) => page.getByLabel(label, { exact: true });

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
  await expect(years).toHaveCount(4);
  await expect(years.nth(0).getByRole("heading")).toContainText("2024");
  await expect(years.nth(3).getByRole("heading")).toContainText("2019 · 2 flights");
  const totals = page.getByTestId("travel-totals");
  await expect(totals).toContainText("Journeys5");
  await expect(totals).toContainText("3 flights · 1 train · 1 bus");
  await expect(totals).toContainText("Countries3");

  const dubai = years.nth(0).getByTestId("flight-row");
  await expect(dubai).toContainText("Dubai DXB → London LHR");
  await expect(dubai).toContainText("Emirates · EK 1");
  await expect(dubai).toContainText("Asha Example");
  await dubai.click();
  await expect(page.getByTestId("flight-detail")).toContainText("e2e-seed-travel-2.png");

  await filter(page, "Traveller").selectOption("Ravi Example");
  await expect(years).toHaveCount(1);
  await expect(years.first().getByRole("heading")).toContainText("2019");
  const goa = years.first().getByTestId("flight-row");
  await expect(goa).toHaveCount(2);
  await expect(goa.first()).toContainText("Goa GOI → Mumbai BOM");
  await expect(goa.first()).toContainText("IndiGo · 6E 346");
  await expect(totals).toContainText("Flights2");
});

test("the Travel page lists trains and buses, and filters by how I travelled", async ({ page }) => {
  await signIn(page, USER_EMAIL);
  await page.goto("/travel");
  const rows = page.getByTestId("flight-row");
  await expect(rows).toHaveCount(5);

  const train = page.locator('[data-testid="flight-row"][data-mode="train"]');
  await expect(train).toHaveCount(1);
  await expect(train).toContainText("Delhi NDLS → Jaipur JP");
  await expect(train).toContainText("12015");
  await expect(train.getByRole("img", { name: "Train" })).toBeVisible();
  const bus = page.locator('[data-testid="flight-row"][data-mode="bus"]');
  await expect(bus).toContainText("Dubai → Abu Dhabi");
  await expect(bus.getByRole("img", { name: "Bus" })).toBeVisible();

  await filter(page, "How").selectOption("train");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toHaveAttribute("data-mode", "train");
  const years = page.getByTestId("travel-year");
  await expect(years).toHaveCount(1);
  await expect(years.first().getByRole("heading")).toContainText("2022 · 1 journey");
  const totals = page.getByTestId("travel-totals");
  await expect(totals).toContainText("Journeys1");
  await expect(totals).toContainText("1 train");

  await filter(page, "How").selectOption("flight");
  await expect(rows).toHaveCount(3);
  await expect(totals).toContainText("Flights3");
});

test("the Travel page shows the spend, and a traveller's share of it", async ({ page }) => {
  await signIn(page, USER_EMAIL);
  await page.goto("/travel");

  const spend = page.getByTestId("travel-spend");
  await expect(spend).toContainText("AED 1,000.01");
  await expect(spend).toContainText("1 of 5 journeys has a price");
  // Split evenly between the two travellers; the last one takes the odd cent.
  const people = page.getByTestId("travel-person");
  await expect(people).toHaveCount(2);
  await expect(people.nth(0)).toContainText("Ravi Example");
  await expect(people.nth(0)).toContainText("2 journeys");
  await expect(people.nth(0)).toContainText("AED 500.01");
  await expect(people.nth(1)).toContainText("Asha Example");
  await expect(people.nth(1)).toContainText("5 journeys");
  await expect(people.nth(1)).toContainText("AED 500.00");

  // A year with no priced journey: no spend, no breakdown.
  await filter(page, "Year").selectOption("2024");
  await expect(spend).not.toContainText("AED");
  await expect(page.getByTestId("travel-by-person")).toHaveCount(0);
  await filter(page, "Year").selectOption("");

  // Picking a traveller from the breakdown: the spend and the prices are their share.
  await people.nth(0).getByRole("button", { name: "Filter by Ravi Example" }).click();
  await expect(filter(page, "Traveller")).toHaveValue("Ravi Example");
  await expect(spend).toContainText("AED 500.01");
  await expect(spend).toContainText("Ravi Example's share");
  await expect(page.getByTestId("travel-by-person")).toHaveCount(0);
  const rows = page.getByTestId("flight-row");
  await expect(rows).toHaveCount(2);
  await rows.nth(1).click();
  const detail = page.getByTestId("flight-detail");
  await expect(detail).toContainText("Ravi Example's share");
  await expect(detail).toContainText("AED 500.01");
  await expect(detail).toContainText("AED 1,000.01");

  await filter(page, "Traveller").selectOption("Asha Example");
  await expect(spend).toContainText("AED 500.00");
  await expect(spend).toContainText("Asha Example's share");
});

test("the Map view draws the routes, and every filter changes them", async ({ page }) => {
  await signIn(page, USER_EMAIL);
  await page.goto("/travel");
  await page.getByRole("button", { name: "Map", exact: true }).click();
  await expect(page).toHaveURL(/[?&]view=map/);

  // The four routes of the five journeys: Mumbai and Goa were flown both ways.
  const map = page.getByTestId("travel-map");
  const routes = map.getByTestId("map-route");
  await expect(routes).toHaveCount(4);
  await expect(map.getByTestId("map-place")).toHaveCount(8);
  await expect(map.locator('[data-testid="map-route"][data-mode="train"]')).toHaveCount(1);
  await expect(map.locator('[data-testid="map-route"][data-mode="bus"]')).toHaveCount(1);
  await expect(map.locator("path[data-visited]").first()).toBeAttached();
  await expect(page.getByTestId("flight-row")).toHaveCount(0);

  // A filter: the map draws what is left, and moves to it.
  const world = map.locator("svg > g").first();
  const before = await world.getAttribute("transform");
  await filter(page, "Traveller").selectOption("Ravi Example");
  await expect(routes).toHaveCount(1);
  await expect(routes.first()).toHaveAttribute("data-journeys", "2");
  await expect(map.getByTestId("map-place")).toHaveCount(2);
  await expect.poll(() => world.getAttribute("transform")).not.toBe(before);

  // A route's card: its journeys, and the traveller's share of the spend.
  await routes.first().focus();
  const card = map.getByTestId("map-card");
  await expect(card).toContainText("Goa GOI");
  await expect(card).toContainText("Mumbai BOM");
  await expect(card).toContainText("2 flights");
  await expect(card).toContainText("AED 500.01");
  await expect(card).toContainText("Ravi Example's share");

  await filter(page, "Traveller").selectOption("");
  await filter(page, "How").selectOption("train");
  await expect(routes).toHaveCount(1);
  await expect(routes.first()).toHaveAttribute("data-mode", "train");

  // The view is in the URL: a reload opens the map again; List brings the rows back.
  await page.reload();
  await expect(page.getByTestId("travel-map").getByTestId("map-route")).toHaveCount(4);
  await page.getByRole("button", { name: "List", exact: true }).click();
  await expect(page).not.toHaveURL(/view=map/);
  await expect(page.getByTestId("travel-map")).toHaveCount(0);
  await expect(page.getByTestId("flight-row")).toHaveCount(5);
});
