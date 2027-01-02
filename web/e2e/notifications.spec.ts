import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// `make e2e` runs `python -m app.cli seed-e2e` first, which gives the E2E user exactly one unread
// notification ("Welcome to Invoice 360") and the admin none.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const ADMIN_EMAIL = "e2e-admin@example.com";
const USER_EMAIL = "e2e-user@example.com";
const WELCOME = "Welcome to Invoice 360";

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

// The sidebar (desktop) and the phone header each have a bell; role queries see only the visible
// one, so look for the badge inside it.
const bell = (page: Page) => page.getByRole("button", { name: /^Notifications/ });
const badge = (page: Page) => bell(page).getByTestId("notification-badge");

test("the user's bell shows 1 unread; marking it read clears the count", async ({ page }, info) => {
  // One seeded notification, so only one project may mark it read.
  test.skip(info.project.name !== "desktop", "desktop only: it changes the seeded data");
  await signIn(page, USER_EMAIL);

  await expect(bell(page)).toHaveAccessibleName("Notifications, 1 unread");
  await expect(badge(page)).toHaveText("1");

  await bell(page).click();
  const item = page.getByTestId("notification-item").filter({ hasText: WELCOME });
  await expect(item).toHaveAttribute("data-unread", "true");
  await item.click();
  await expect(item).not.toHaveAttribute("data-unread");
  await page.keyboard.press("Escape");

  await expect(bell(page)).toHaveAccessibleName("Notifications");
  await expect(badge(page)).toHaveCount(0);

  // Still read after a reload: it was saved, not just hidden.
  await page.reload();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await expect(bell(page)).toHaveAccessibleName("Notifications");
});

test("the bell sits in the header on a phone and opens the list", async ({ page }, info) => {
  test.skip(info.project.name !== "phone", "phone only");
  await signIn(page, USER_EMAIL);
  await expect(
    page.locator("header").getByRole("button", { name: /^Notifications/ }),
  ).toBeVisible();
  await bell(page).click();
  // The list holds the newest 20, and the upload tests add one per unclear photo as the same
  // user meanwhile: the welcome notice may no longer be among them, so any item will do.
  await expect(page.getByTestId("notification-item").first()).toBeVisible();
});

test("another user sees none of these notifications", async ({ page }) => {
  await signIn(page, ADMIN_EMAIL);
  await expect(bell(page)).toHaveAccessibleName("Notifications");
  await expect(badge(page)).toHaveCount(0);
  await bell(page).click();
  await expect(page.getByText("No notifications")).toBeVisible();
  await expect(page.getByText(WELCOME)).toHaveCount(0);
});
