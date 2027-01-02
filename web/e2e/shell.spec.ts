import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Seeded by `python -m app.cli seed-e2e` (run by `make e2e`).
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const ADMIN = { email: "e2e-admin@example.com", name: "E2E admin" };
const USER = { email: "e2e-user@example.com", name: "E2E user" };

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page, email: string, path = "/") {
  await page.goto(path);
  await expect(page).toHaveURL(/\/sign-in/);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

async function openUserMenu(page: Page) {
  await page.getByRole("button", { name: "User menu" }).click();
}

async function navLinks(page: Page, isPhone: boolean): Promise<string[]> {
  const nav = page.getByRole("navigation", { name: "Main" });
  const links = await nav.getByRole("link").allTextContents();
  if (!isPhone) return links.map((l) => l.trim());
  await nav.getByRole("button", { name: "More" }).click();
  const menu = page.getByRole("menu");
  await expect(menu.getByRole("menuitem").first()).toBeVisible();
  const more = await menu.getByRole("menuitem").allTextContents();
  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();
  return [...links, ...more].map((l) => l.trim());
}

test("signed out is sent to sign-in, keeping where they were going", async ({ page }) => {
  await page.goto("/invoices");
  await expect(page).toHaveURL(/\/sign-in\?next=%2Finvoices$/);
});

test("a wrong password shows a generic message", async ({ page }) => {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(USER.email);
  await page.getByLabel("Password").fill("not the password");
  await page.getByRole("button", { name: "Sign in" }).click();
  // Scoped to the form: Next.js also renders an (empty) route announcer with role="alert".
  await expect(page.locator("form").getByRole("alert")).toHaveText("Incorrect email or password.");
});

test("admin: sign in, see the shell with admin tabs, sign out", async ({ page }, info) => {
  await signIn(page, ADMIN.email);
  await expect(page).toHaveURL(/\/overview$/);
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();

  const links = await navLinks(page, info.project.name === "phone");
  expect(links).toEqual(expect.arrayContaining(["Invoice types", "Admin", "Overview"]));

  await openUserMenu(page);
  await expect(page.getByTestId("user-menu-name")).toHaveText(ADMIN.name);
  await expect(page.getByTestId("user-menu-role")).toHaveText("Admin");
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/sign-in$/);

  // The session is gone: protected pages send us back.
  await page.goto("/overview");
  await expect(page).toHaveURL(/\/sign-in/);
});

test("user: no admin tabs, and admin pages are not found", async ({ page }, info) => {
  await signIn(page, USER.email, "/insights");
  await expect(page).toHaveURL(/\/insights$/);

  const links = await navLinks(page, info.project.name === "phone");
  expect(links).toContain("Settings");
  expect(links).not.toContain("Admin");
  expect(links).not.toContain("Invoice types");

  await page.goto("/admin");
  await expect(page.getByText("Coming in M0")).toHaveCount(0);
  await expect(page.getByText(/not found|could not be found/i)).toBeVisible();
});

test("an unknown address shows a page not found inside the app, with its menu", async ({
  page,
}, info) => {
  await signIn(page, USER.email, "/insights");
  await page.goto("/no-such-page/at-all");
  await expect(page.getByTestId("app-shell")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Page not found", level: 1 })).toBeVisible();
  const links = await navLinks(page, info.project.name === "phone");
  expect(links).toContain("Overview");
  await page.getByRole("link", { name: "Go to the Overview" }).click();
  await expect(page).toHaveURL(/\/overview$/);
  await expect(page.getByRole("heading", { name: "Overview", level: 1 })).toBeVisible();
});

test("the layout fits a 380px phone", async ({ page }, info) => {
  test.skip(info.project.name !== "phone", "phone only");
  await signIn(page, USER.email);
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
});
