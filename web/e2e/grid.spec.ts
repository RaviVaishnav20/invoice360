import { expect, test, type Page } from "@playwright/test";

import { TABS } from "./tabs";
import { SIGN_IN_TIMEOUT } from "./timeouts";

// Seeded by `python -m app.cli seed-e2e` (run by `make e2e`).
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER = "e2e-user@example.com";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page) {
  await page.goto("/");
  await expect(page).toHaveURL(/\/sign-in/);
  await page.getByLabel("Email").fill(USER);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

async function open(page: Page, path: string) {
  await page.goto(path);
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
  await expect(page.getByRole("main").getByRole("heading", { level: 1 })).toBeVisible();
  await page.waitForLoadState("networkidle");
}

// The eight-point grid (S-35.2). `lib/spacing-grid.test.ts` checks the classes; this measures
// what the browser drew.
test("on every tab the cards' padding and gaps are multiples of 8", async ({ page }) => {
  // Ten pages, each waited for until it is quiet.
  test.slow();
  await signIn(page);
  for (const [path] of TABS) {
    await open(page, path);
    const offGrid = await page.getByRole("main").evaluate((main) => {
      const cards = Array.from(main.querySelectorAll<HTMLElement>('[data-slot="card"]'));
      const parts = cards.flatMap((card) => [
        card,
        ...Array.from(card.querySelectorAll<HTMLElement>('[data-slot^="card-"]')),
      ]);
      // What lays the cards out: the page, and whatever holds each card.
      const holders = cards.map((card) => card.parentElement).filter((el) => el !== null);
      const measured = new Set<HTMLElement>([main as HTMLElement, ...parts, ...holders]);
      const found: string[] = [];
      for (const el of measured) {
        if (!el.checkVisibility()) continue;
        const style = getComputedStyle(el);
        for (const property of [
          "padding-top",
          "padding-right",
          "padding-bottom",
          "padding-left",
          "row-gap",
          "column-gap",
        ]) {
          const size = parseFloat(style.getPropertyValue(property)) || 0;
          if (size % 8 !== 0) {
            const name = el.dataset.slot ?? el.dataset.testid ?? el.tagName.toLowerCase();
            found.push(`${name} ${property}: ${size}px`);
          }
        }
      }
      return found;
    });
    expect(offGrid, path).toEqual([]);
  }
});

test("the page padding is the same on every tab", async ({ page }, testInfo) => {
  const padding = testInfo.project.name === "phone" ? "16px" : "32px";
  await signIn(page);
  for (const [path] of TABS) {
    await page.goto(path);
    const main = page.getByRole("main");
    await expect(main, path).toHaveCSS("padding-left", padding);
    await expect(main, path).toHaveCSS("padding-top", padding);
  }
});

test("buttons, inputs and selects are 32 or 40px high, 40px on a phone", async ({
  page,
}, testInfo) => {
  const allowed = testInfo.project.name === "phone" ? [40] : [32, 40];
  await signIn(page);
  let measured = 0;
  for (const [path] of TABS) {
    await open(page, path);
    const heights = await page
      .locator('[data-slot="button"], [data-slot="input"], [data-slot="native-select"]')
      .evaluateAll((controls) =>
        controls
          .filter((el) => el.checkVisibility())
          .map((el) => {
            const name = el.getAttribute("aria-label") ?? el.textContent?.trim() ?? "";
            return {
              control: `${el.dataset.slot} ${name}`.trim(),
              height: Math.round(el.getBoundingClientRect().height),
            };
          }),
      );
    measured += heights.length;
    expect(
      heights.filter((c) => !allowed.includes(c.height)),
      path,
    ).toEqual([]);
  }
  expect(measured).toBeGreaterThan(0);
});
