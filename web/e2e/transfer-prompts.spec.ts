import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Transfers to check: pick the account it went to (S-34.8). `make e2e` seeds the E2E user with
// "e2e-prompt-statement.pdf": a current account's statement holding one probable own transfer per
// project whose description names no account, and an "E2E Prompt savings ••5501" account. Each
// project answers its own row, so the two can run at the same time.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const FILENAME = "e2e-prompt-statement.pdf";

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

/** The seeded statement's id, from the real API. */
async function seededStatement(page: Page): Promise<string> {
  const res = await page.request.get("/api/documents?status=processed&limit=100");
  const { items } = (await res.json()) as { items: { id: string; original_filename: string }[] };
  const seeded = items.find((d) => d.original_filename === FILENAME);
  expect(seeded, "make e2e seeds the statement with transfers to check").toBeDefined();
  const detail = await page.request.get(`/api/documents/${seeded!.id}`);
  const { statement_id } = (await detail.json()) as { statement_id: string | null };
  expect(statement_id).toBeTruthy();
  return statement_id!;
}

test("a transfer that names no account is answered by picking one, then a new one", async ({
  page,
}, testInfo) => {
  const phone = testInfo.project.name === "phone";
  const row = phone ? "OWN ACCOUNT TRANSFER E2E PHONE" : "OWN ACCOUNT TRANSFER E2E DESKTOP";
  const last4 = phone ? "7702" : "7701";
  await signIn(page);
  await page.goto(`/statements/${await seededStatement(page)}`);
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  const prompt = page.getByTestId("transfer-prompt").filter({ hasText: row });
  await expect(prompt).toContainText("Looks like a transfer to your own account. Which one?");
  // No "Yes, add it": the description names neither the bank nor the digits.
  await expect(prompt.getByRole("button", { name: "Yes, add it" })).toHaveCount(0);

  // One of the user's accounts: the statement's own isn't offered.
  const picker = prompt.getByLabel("Which account did it go to?");
  await expect(picker.locator("option", { hasText: "E2E Prompt current" })).toHaveCount(0);
  await picker.selectOption({ label: "E2E Prompt savings · ••5501 · AED" });
  await expect(prompt).toContainText(
    "Looks like a transfer to your Emirates NBD savings account ••5501. Upload its statement to match it.",
  );

  // Changed to a new account, added in the prompt.
  await prompt.getByRole("button", { name: "Change account" }).click();
  await prompt.getByLabel("Which account did it go to?").selectOption({ label: "A new account…" });
  await expect(prompt.getByLabel("Type")).toHaveValue("savings");
  await prompt.getByLabel("Bank").fill("E2E Prompt Bank");
  await prompt.getByLabel("Last 4 digits").fill(last4);
  await prompt.getByRole("button", { name: "Add", exact: true }).click();
  await expect(prompt).toContainText(
    `Looks like a transfer to your E2E Prompt Bank savings account ••${last4}.`,
  );
  await expect(prompt.getByRole("button", { name: "Change account" })).toBeVisible();
});
