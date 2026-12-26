import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Statement passwords (S-24.2). `make e2e` seeds the E2E user with no saved passwords. Each run
// uses its own bank name, so parallel and repeated runs don't trip over each other's rows.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const ADMIN_EMAIL = "e2e-admin@example.com";
const STATEMENT_PASSWORD = "Zq7kPw3x";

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

test("a user saves, replaces and deletes a statement password, which is never shown", async ({
  page,
}, testInfo) => {
  const bank = `Test Bank ${testInfo.project.name} ${Math.random().toString(36).slice(2, 8)}`;
  const name = `${bank} (all accounts)`;
  await signIn(page, USER_EMAIL);
  await page.goto("/settings");
  const section = page.locator("#statement-passwords");
  await expect(section.getByRole("heading", { name: "Statement passwords" })).toBeVisible();

  // A hint that gives the password away is refused.
  await section.getByRole("button", { name: "Add password" }).click();
  const form = section.getByRole("form", { name: "Add password" });
  await form.getByLabel("For").selectOption("other");
  await form.getByLabel("Bank").fill(bank);
  await form.getByLabel("Password", { exact: true }).fill(STATEMENT_PASSWORD);
  await form.getByLabel("Hint (optional)").fill(`It is ${STATEMENT_PASSWORD}`);
  await form.getByRole("button", { name: "Save" }).click();
  await expect(form.getByRole("alert")).toHaveText("The hint can't contain the password.");

  await form.getByLabel("Hint (optional)").fill("Date of birth, DDMMYYYY");
  await form.getByRole("button", { name: "Save" }).click();
  const list = section.getByRole("list", { name: "Statement passwords" });
  await expect(list.getByText(name)).toBeVisible();
  await expect(list).toContainText("Saved · Hint: Date of birth, DDMMYYYY");

  // Never shown again: not on the page, not in the API's answer.
  await expect(page.locator("body")).not.toContainText(STATEMENT_PASSWORD);
  const api = await page.request.get("/api/passwords");
  expect(api.ok()).toBe(true);
  expect(await api.text()).not.toContain(STATEMENT_PASSWORD);

  // The same bank again is refused.
  await section.getByRole("button", { name: "Add password" }).click();
  const again = section.getByRole("form", { name: "Add password" });
  await again.getByLabel("For").selectOption("other");
  await again.getByLabel("Bank").fill(bank.toLowerCase());
  await again.getByLabel("Password", { exact: true }).fill("another-one");
  await again.getByRole("button", { name: "Save" }).click();
  await expect(again.getByRole("alert")).toHaveText(
    "This bank already has a password. Replace it instead.",
  );
  await again.getByRole("button", { name: "Cancel" }).click();

  // Replace it with "ask every time".
  await list.getByRole("button", { name: `Replace the password for ${name}` }).click();
  const replace = section.getByRole("form", { name: `Replace the password for ${name}` });
  await expect(replace.getByLabel("Hint (optional)")).toHaveValue("Date of birth, DDMMYYYY");
  await replace.getByLabel("Ask every time (don't save the password)").check();
  await expect(replace.getByLabel("Password", { exact: true })).toBeDisabled();
  await replace.getByRole("button", { name: "Save" }).click();
  await expect(list).toContainText("Ask every time · Hint: Date of birth, DDMMYYYY");

  // Delete it.
  page.once("dialog", (dialog) => void dialog.accept());
  await list.getByRole("button", { name: `Delete the password for ${name}` }).click();
  await expect(section.getByText(name)).toHaveCount(0);
});

test("the admin's view-as can't read or save statement passwords", async ({ page }) => {
  await signIn(page, ADMIN_EMAIL);
  await page.goto("/admin");
  await page.getByRole("button", { name: "View as E2E user", exact: true }).click();
  await expect(page).toHaveURL(/\/overview$/);

  expect((await page.request.get("/api/passwords")).status()).toBe(403);
  const save = await page.request.post("/api/passwords", {
    data: { bank: "FAB", password: STATEMENT_PASSWORD },
  });
  expect(save.status()).toBe(403);

  await page.getByTestId("view-as-banner").getByRole("button", { name: "Exit" }).click();
  await expect(page).toHaveURL(/\/admin$/);
});
