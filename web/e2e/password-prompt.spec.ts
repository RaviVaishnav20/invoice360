import { randomBytes } from "node:crypto";

import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

import { protectedPdf } from "./protected-pdf";

// The "password needed" prompt (S-24.3). Protected PDFs are made here with a random password, so
// parallel projects and repeated runs never open each other's files with a saved password.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";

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

// --- Helpers ---

async function upload(page: Page, name: string, buffer: Buffer) {
  await page
    .getByLabel("Choose files")
    .setInputFiles([{ name, mimeType: "application/pdf", buffer }]);
  await expect(page.getByTestId("upload-row").filter({ hasText: name })).toHaveAttribute(
    "data-outcome",
    "stored",
  );
}

type Doc = { id: string; status: string; original_filename: string };

async function documentNamed(page: Page, name: string): Promise<Doc | undefined> {
  const res = await page.request.get("/api/documents?limit=50");
  const body = (await res.json()) as { items: Doc[] };
  return body.items.find((d) => d.original_filename === name);
}

/** The status once preprocessing is over (the password was or wasn't found). */
async function settledStatus(page: Page, name: string): Promise<string> {
  let status = "";
  await expect
    .poll(
      async () => {
        status = (await documentNamed(page, name))?.status ?? "";
        return ["", "queued", "preprocessing"].includes(status);
      },
      { timeout: 30_000 },
    )
    .toBe(false);
  return status;
}

test.beforeEach(async ({ page }) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
});

test("a protected statement asks for its password once, then next month's opens by itself", async ({
  page,
}) => {
  const tag = randomBytes(4).toString("hex");
  const bank = `E2E Bank ${tag}`;
  const secret = `Pw${randomBytes(6).toString("hex")}`;
  const november = `E2EBank${tag}_Statement_Nov.pdf`;
  const december = `E2EBank${tag}_Statement_Dec.pdf`;

  await upload(page, november, protectedPdf(secret));
  expect(await settledStatus(page, november)).toBe("password_needed");
  await page
    .getByTestId("batch-document")
    .filter({ hasText: november })
    .getByRole("button")
    .click();
  const panel = page.getByTestId("document-panel");
  await expect(panel.getByTestId("fix-reason")).toHaveText(
    "Password protected. Enter its password to open it.",
  );
  const prompt = panel.getByTestId("password-prompt");
  await expect(prompt).toContainText("5 tries left");
  await expect(panel.getByRole("button", { name: "Replace file" })).toBeVisible();

  // A wrong password says so and costs a try.
  await prompt.getByLabel("Password", { exact: true }).fill("not-the-password");
  await prompt.getByRole("button", { name: "Open" }).click();
  await expect(prompt.getByRole("alert")).toHaveText("That password didn't work. Try again.");
  await expect(prompt).toContainText("4 tries left");
  await expect(prompt.getByLabel("Password", { exact: true })).toHaveValue("");

  // The right one, saved for the bank. Its name isn't one of the user's banks yet, so "Save"
  // starts unticked.
  const save = prompt.getByLabel("Save for this account or bank");
  await expect(save).not.toBeChecked();
  await save.check();
  await prompt.getByLabel("Save for", { exact: true }).selectOption("other");
  await prompt.getByLabel("Bank or company").fill(bank);
  await prompt.getByLabel("Hint (optional)").fill("Random test password");
  await prompt.getByLabel("Password", { exact: true }).fill(secret);
  await prompt.getByRole("button", { name: "Open" }).click();
  await expect(panel.getByTestId("password-prompt")).toHaveCount(0);
  expect(await settledStatus(page, november)).not.toBe("password_needed");
  // The file stays encrypted, so the panel shows the page rendered from it.
  await expect(panel.getByRole("img", { name: "Page 1" })).toBeVisible({ timeout: 15_000 });
  await expect(panel).not.toContainText("password protected");
  await expect(page.locator("body")).not.toContainText(secret);

  // Next month's statement from the same bank: no prompt.
  await upload(page, december, protectedPdf(secret));
  expect(await settledStatus(page, december)).not.toBe("password_needed");

  // Clean up: the saved password, so later runs start clean.
  const saved = (await (await page.request.get("/api/passwords")).json()) as {
    id: string;
    bank: string;
  }[];
  const row = saved.find((s) => s.bank === bank);
  expect(row).toBeDefined();
  expect((await page.request.delete(`/api/passwords/${row!.id}`)).status()).toBe(204);
});
