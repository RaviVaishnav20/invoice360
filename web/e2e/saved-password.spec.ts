import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Opening a "password needed" document with a saved password (S-34.5). `make e2e` seeds the E2E
// admin's own statements, one per project ("E2ESavedBank_Statement_<project>.pdf"), locked with a
// password made up for the run and saved for "E2E Saved Bank", plus a saved password for "E2E
// Other Bank" that doesn't open them. Seeded for the admin because no other test saves a password
// for it: saving one queues its password-needed documents again. The test never knows the
// password: it only picks it from the dropdown.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const ADMIN_EMAIL = "e2e-admin@example.com";
const SAVED_BANK = "E2E Saved Bank (all accounts)";
const WRONG_BANK = "E2E Other Bank (all accounts)";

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

type Doc = { id: string; status: string; original_filename: string; batch_id: string };

async function documentNamed(page: Page, name: string): Promise<Doc | undefined> {
  const res = await page.request.get("/api/documents?limit=100");
  const { items } = (await res.json()) as { items: Doc[] };
  return items.find((d) => d.original_filename === name);
}

/** Show only the seeded statement's batch on the Upload tab. */
async function onlyTheSeededBatch(page: Page, seeded: Doc): Promise<void> {
  await page.route(
    (url) => url.pathname === "/api/batches",
    async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as { items: { id: string }[]; total: number };
      const kept = body.items.filter((b) => b.id === seeded.batch_id);
      await route.fulfill({ response, json: { ...body, items: kept, total: kept.length } });
    },
  );
}

test("a password-needed statement opens by picking a saved password", async ({
  page,
}, testInfo) => {
  const filename = `E2ESavedBank_Statement_${testInfo.project.name}.pdf`;
  await signIn(page);
  const seeded = await documentNamed(page, filename);
  expect(seeded?.status, "make e2e seeds the locked statement").toBe("password_needed");
  await onlyTheSeededBatch(page, seeded!);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  await page
    .getByTestId("batch-document")
    .filter({ hasText: filename })
    .getByRole("button")
    .click();
  const prompt = page.getByTestId("document-panel").getByTestId("password-prompt");

  // "Use a saved password" comes first, with the bank the file is from picked.
  await expect(prompt.getByLabel("Use a saved password")).toBeChecked();
  const select = prompt.getByLabel("Saved password", { exact: true });
  await expect(select.locator("option:checked")).toHaveText(
    `${SAVED_BANK} · Hint: Made up for this test run`,
  );
  await expect(select.locator("option")).toHaveCount(2);
  await expect(prompt.getByLabel("Password", { exact: true })).toHaveCount(0);

  // A saved password that doesn't open it says so and costs no try.
  await select.selectOption({ label: `${WRONG_BANK} · Hint: Made up for this test run` });
  await prompt.getByRole("button", { name: "Open" }).click();
  await expect(prompt.getByRole("alert")).toHaveText("That saved password didn't open this file.");
  await prompt.getByLabel("Enter a new password").check();
  await expect(prompt.getByLabel("Password", { exact: true })).toBeVisible();
  await expect(prompt).toContainText("5 tries left");

  // The right one opens it.
  await prompt.getByLabel("Use a saved password").check();
  await select.selectOption({ label: `${SAVED_BANK} · Hint: Made up for this test run` });
  await prompt.getByRole("button", { name: "Open" }).click();
  await expect(page.getByTestId("password-prompt")).toHaveCount(0);
  await expect
    .poll(async () => (await documentNamed(page, filename))?.status, { timeout: 30_000 })
    .not.toMatch(/^(password_needed|queued|preprocessing)$/);
});
