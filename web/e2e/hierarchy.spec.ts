import { expect, test, type Locator, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Seeded by `python -m app.cli seed-e2e` (run by `make e2e`).
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER = "e2e-user@example.com";

/** Every tab a user has, with its page title. */
const TABS: [path: string, title: string][] = [
  ["/overview", "Overview"],
  ["/invoices", "Invoices"],
  ["/upload", "Upload"],
  ["/email", "Email"],
  ["/assets", "Assets and warranties"],
  ["/recurring", "Recurring"],
  ["/insights", "Insights"],
  ["/travel", "Travel"],
  ["/accounts", "Accounts and statements"],
  ["/settings", "Settings"],
];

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

type Style = { size: number; weight: number; color: string };

async function styleOf(locator: Locator): Promise<Style> {
  return locator.evaluate((el) => {
    const style = getComputedStyle(el);
    return {
      size: parseFloat(style.fontSize),
      weight: Number(style.fontWeight),
      color: style.color,
    };
  });
}

test("every tab has one page title, larger than anything else in the page", async ({ page }) => {
  await signIn(page);
  for (const [path, title] of TABS) {
    await page.goto(path);
    const main = page.getByRole("main");
    const h1 = main.getByRole("heading", { level: 1 });
    await expect(h1, path).toHaveCount(1);
    await expect(h1, path).toHaveText(title);
    const titleStyle = await styleOf(h1);
    const largest = await main.evaluate((el) =>
      Math.max(
        ...Array.from(el.querySelectorAll<HTMLElement>("*:not(h1)"))
          .filter((node) => node.checkVisibility() && node.childElementCount === 0)
          .map((node) => parseFloat(getComputedStyle(node).fontSize)),
      ),
    );
    expect(titleStyle.size, path).toBeGreaterThan(largest);
  }
});

test("title, section title and label step down in that order", async ({ page }) => {
  await signIn(page);
  await page.goto("/settings");
  const main = page.getByRole("main");
  const title = await styleOf(main.getByRole("heading", { level: 1 }));
  const section = await styleOf(main.getByRole("heading", { level: 2, name: "Profile" }));
  const label = await styleOf(main.locator("label[for]", { hasText: "Name" }).first());
  const value = await styleOf(main.getByLabel("Name", { exact: true }));

  expect(title.size).toBeGreaterThan(section.size);
  expect(section.size).toBeGreaterThan(label.size);
  expect(section.weight).toBeGreaterThanOrEqual(600);
  // A label names a value, so it is the quieter of the two.
  expect(label.size).toBeLessThan(value.size);
  expect(label.color).not.toBe(value.color);
});

test("the sidebar marks the page being shown", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name === "phone", "The sidebar is on desktop only.");
  await signIn(page);
  await page.goto("/invoices");
  const nav = page.getByRole("navigation", { name: "Main" });
  const current = await styleOf(nav.getByRole("link", { name: "Invoices" }));
  const other = await styleOf(nav.getByRole("link", { name: "Overview" }));
  expect(current.weight).toBeGreaterThan(other.weight);
  expect(current.color).not.toBe(other.color);
});

// A page whose first render in the browser differs from the server's is rebuilt from scratch,
// with an error in the console (reported on Travel after S-34.37).
test("no tab fails to hydrate", async ({ page }) => {
  const problems: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error" && /hydrat/i.test(message.text())) problems.push(message.text());
  });
  page.on("pageerror", (error) => {
    if (/hydrat/i.test(error.message)) problems.push(error.message);
  });
  await signIn(page);
  for (const [path] of [...TABS, ["/travel?view=map", ""]]) {
    await page.goto(path);
    await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
    await expect(page.getByRole("main").getByRole("heading", { level: 1 })).toBeVisible();
    expect(problems, path).toEqual([]);
  }
});
