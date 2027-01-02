import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Admin "view as" (S-15.2). `make e2e` seeds the E2E admin and the E2E user, who has invoices
// from "E2E Corner Shop" (app.cli E2E_INVOICES). View-as belongs to one session, so the desktop
// and phone runs don't affect each other.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const ADMIN_EMAIL = "e2e-admin@example.com";
const VIEWED = "E2E user";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

test("an admin views a user's spending read-only, and the audit log shows it", async ({ page }) => {
  await signIn(page);
  await page.goto("/admin");
  await page.getByRole("button", { name: `View as ${VIEWED}`, exact: true }).click();

  // The user's Overview, with the banner and the spending tabs only.
  await expect(page).toHaveURL(/\/overview$/);
  const banner = page.getByTestId("view-as-banner");
  await expect(banner).toContainText(`Viewing as ${VIEWED} (read-only)`);
  await expect(page.getByRole("link", { name: "Upload" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Admin" })).toHaveCount(0);

  // Their invoices, and one opened read-only: no document, no form, no Save.
  await page.goto("/invoices?q=corner+shop");
  const rows = page.getByTestId("invoice-row").filter({ visible: true });
  await expect(rows).toHaveCount(3);
  await rows.first().getByTestId("invoice-link").click();
  await expect(page.getByTestId("invoice-summary")).toBeVisible();
  await expect(page.getByTestId("invoice-title")).toHaveText("E2E Corner Shop");
  await expect(page.getByTestId("invoice-save")).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Document" })).toHaveCount(0);

  // An edit straight to the API is refused.
  const invoiceId = new URL(page.url()).pathname.split("/").pop();
  const edit = await page.request.put(`/api/invoices/${invoiceId}`, {
    data: { header: { merchant: "Changed" }, lines: [] },
  });
  expect(edit.status()).toBe(403);

  // Pages outside spending send the admin back to the Overview.
  await page.goto("/upload");
  await expect(page).toHaveURL(/\/overview$/);

  // Exit returns to Admin, where the audit log shows the session.
  await banner.getByRole("button", { name: "Exit" }).click();
  await expect(page).toHaveURL(/\/admin$/);
  await expect(page.getByTestId("view-as-banner")).toHaveCount(0);
  const audit = page.getByTestId("audit-list");
  await expect(audit).toContainText(`started viewing as ${VIEWED} (read-only)`);
  await expect(audit).toContainText(`stopped viewing as ${VIEWED}`);
});

test("starting or leaving view as reloads the admin's other open tabs (S-36.10)", async ({
  page,
  context,
}) => {
  await signIn(page);
  // A second tab of the same session, left on the admin's own invoices.
  const other = await context.newPage();
  await other.goto("/invoices");
  await other.locator("html[data-hydrated]").waitFor({ state: "attached" });
  await expect(other.getByTestId("view-as-banner")).toHaveCount(0);

  await page.goto("/admin");
  await page.getByRole("button", { name: `View as ${VIEWED}`, exact: true }).click();
  await expect(page).toHaveURL(/\/overview$/);
  // The other tab reloads by itself: it shows the viewed user's data, and says so.
  await expect(other.getByTestId("view-as-banner")).toContainText(`Viewing as ${VIEWED}`);

  await page.getByTestId("view-as-banner").getByRole("button", { name: "Exit" }).click();
  await expect(page).toHaveURL(/\/admin$/);
  await expect(other.getByTestId("view-as-banner")).toHaveCount(0);
  await other.close();
});
