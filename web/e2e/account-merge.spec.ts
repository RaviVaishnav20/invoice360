import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Merge two accounts into one (S-34.18). `make e2e` seeds, per project, two ADCB savings accounts
// that are really one: "E2E Merge Keep <PROJECT>" with a March 2024 statement and "E2E Merge Away
// <PROJECT>" with an April 2024 one. Each project merges its own pair.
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

type ApiAccount = { id: string; nickname: string | null; type: string };
type ApiCoverage = { account_id: string; months: { month: string; status: string }[] };

/** The months of the account's statements that are covered, from the real API. */
async function coveredMonths(page: Page, accountId: string): Promise<string[]> {
  const response = await page.request.get("/api/accounts/coverage");
  expect(response.ok()).toBe(true);
  const found = ((await response.json()) as ApiCoverage[]).find((c) => c.account_id === accountId);
  return (found?.months ?? []).filter((m) => m.status === "covered").map((m) => m.month);
}

test("merging two seeded accounts leaves one with both statements", async ({ page }, testInfo) => {
  const project = testInfo.project.name.toUpperCase();
  const keepName = `E2E Merge Keep ${project}`;
  const awayName = `E2E Merge Away ${project}`;
  const digit = project === "PHONE" ? 1 : 0; // as `E2E_MERGE_ACCOUNTS` numbers the projects
  await signIn(page, USER_EMAIL);

  const accounts = (await (await page.request.get("/api/accounts")).json()) as ApiAccount[];
  const keep = accounts.find((a) => a.nickname === keepName);
  const away = accounts.find((a) => a.nickname === awayName);
  expect(keep && away, "make e2e seeds the accounts to merge").toBeTruthy();
  expect(await coveredMonths(page, keep!.id)).toEqual(["2024-03"]);

  await page.goto("/accounts");
  const card = page.getByTestId("account").filter({ hasText: awayName });
  await card.getByRole("button", { name: "Show details" }).click();
  await card.getByRole("button", { name: "Merge into another account" }).click();
  const panel = card.getByTestId("merge-account");
  await panel.getByLabel("Keep this account").selectOption({ label: `${keepName} ••61${digit}1` });
  await expect(panel.getByTestId("merge-preview")).toContainText(`Moves to ${keepName}:`);
  await expect(panel.getByTestId("merge-preview")).toContainText("1 statement");
  await panel.getByRole("button", { name: "Merge", exact: true }).click();

  await expect(page.getByTestId("merged-notice")).toContainText(`Merged into ${keepName}`);
  await expect(page.getByTestId("merged-notice")).toBeInViewport();
  await expect(page.getByTestId("account").filter({ hasText: awayName })).toHaveCount(0);
  expect(await coveredMonths(page, keep!.id)).toEqual(["2024-03", "2024-04"]);

  // Then rename it and make it a current account, from the edit form the notice opens.
  await page.getByRole("link", { name: "edit it in Settings" }).click();
  const section = page.locator("#accounts");
  const form = section.getByRole("form", { name: `Edit ${keepName}` });
  await expect(form).toBeVisible();
  await form.getByLabel("Type").selectOption("current");
  await form.getByLabel("Nickname (optional)").fill(`E2E Merged Current ${project}`);
  await form.getByRole("button", { name: "Save" }).click();
  const list = section.getByRole("list", { name: "Accounts" });
  await expect(list.getByText(`E2E Merged Current ${project}`)).toBeVisible();
  await expect(list.getByText(awayName)).toHaveCount(0);
  expect(await coveredMonths(page, keep!.id)).toEqual(["2024-03", "2024-04"]);
});
