import { expect, test, type Page } from "@playwright/test";

// Accounts and cards (S-24.1). `make e2e` seeds the E2E user with no accounts. The desktop and
// phone runs use different last 4 digits, so they don't trip over each other's accounts.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const ADMIN_EMAIL = "e2e-admin@example.com";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page, email: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible();
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

test("a user adds, edits, archives and restores accounts, and sees them on the tab", async ({
  page,
}, testInfo) => {
  const digits = testInfo.project.name === "phone" ? "48" : "47";
  const visa = `ENBD Visa ${testInfo.project.name}`;
  await signIn(page, USER_EMAIL);
  await page.goto("/settings");
  const section = page.locator("#accounts");

  // A full card number is refused and nothing is saved.
  await section.getByRole("button", { name: "Add account or card" }).click();
  const form = section.getByRole("form", { name: "Add account or card" });
  await form.getByLabel("Type").selectOption("credit_card");
  await form.getByLabel("Country").selectOption("AE");
  await form.getByLabel("Bank").fill("Emirates NBD");
  await form.getByLabel("Last 4 digits").fill(`4111 1111 1111 ${digits}21`);
  await form.getByLabel("Nickname (optional)").fill(visa);
  await form.getByRole("button", { name: "Add" }).click();
  await expect(form.getByRole("alert")).toHaveText(
    "Enter only the last 4 digits, not the full number.",
  );

  await form.getByLabel("Last 4 digits").fill(`${digits}21`);
  await form.getByRole("button", { name: "Add" }).click();
  const list = section.getByRole("list", { name: "Accounts" });
  await expect(list.getByText(visa)).toBeVisible();
  await expect(list).toContainText(`Emirates NBD · ••${digits}21 · AED`);

  // India picks INR by itself.
  await section.getByRole("button", { name: "Add account or card" }).click();
  const second = section.getByRole("form", { name: "Add account or card" });
  await second.getByLabel("Type").selectOption("savings");
  await second.getByLabel("Country").selectOption("IN");
  await expect(second.getByLabel("Currency")).toHaveValue("INR");
  await expect(second.getByLabel("Name on card (optional)")).toHaveCount(0);
  await second.getByLabel("Bank").fill("HDFC Bank");
  await second.getByLabel("Last 4 digits").fill(`${digits}88`);
  await second.getByLabel("Nickname (optional)").fill(`HDFC Savings ${testInfo.project.name}`);
  await second.getByRole("button", { name: "Add" }).click();
  await expect(list).toContainText(`HDFC Bank · ••${digits}88 · INR`);

  // Edit the nickname, then archive and restore.
  await list.getByRole("button", { name: `Edit ${visa}` }).click();
  const edit = section.getByRole("form", { name: `Edit ${visa}` });
  await edit.getByLabel("Nickname (optional)").fill(`${visa} travel`);
  await edit.getByRole("button", { name: "Save" }).click();
  await expect(list.getByText(`${visa} travel`)).toBeVisible();

  await list.getByRole("button", { name: `Archive ${visa} travel` }).click();
  await expect(list.getByText(`${visa} travel`)).toHaveCount(0);
  await section.getByText(/^Archived \(\d+\)$/).click();
  await section.getByRole("button", { name: `Restore ${visa} travel` }).click();
  await expect(list.getByText(`${visa} travel`)).toBeVisible();

  // The tab lists them.
  await page.goto("/accounts");
  await expect(page.getByRole("heading", { name: "Accounts and statements" })).toBeVisible();
  await expect(page.getByRole("list", { name: "Accounts" })).toContainText(`${visa} travel`);
});

test("the admin's view-as has no accounts tab and can't open it", async ({ page }) => {
  await signIn(page, ADMIN_EMAIL);
  await page.goto("/admin");
  await page.getByRole("button", { name: "View as E2E user", exact: true }).click();
  await expect(page).toHaveURL(/\/overview$/);
  await expect(page.getByRole("link", { name: "Accounts and statements" })).toHaveCount(0);

  const api = await page.request.get("/api/accounts");
  expect(api.status()).toBe(403);
  await page.goto("/accounts");
  await expect(page).toHaveURL(/\/overview$/);

  await page.getByTestId("view-as-banner").getByRole("button", { name: "Exit" }).click();
  await expect(page).toHaveURL(/\/admin$/);
});
