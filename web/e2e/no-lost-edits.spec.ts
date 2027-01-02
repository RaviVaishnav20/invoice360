import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// No lost edits, no misleading figures (S-35.6). `make e2e` seeds "E2E Delete Shop" with one invoice
// in review per project for this test (E2E-S-DESKTOP, E2E-S-PHONE, `E2E_QUEUE_SAVE_INVOICES`). The
// queue is shared with other tests, so the run steps through it to its own invoice.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const LEAVE_QUESTION = "Leave without saving? Your changes will be lost.";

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

test("an edit in review is asked about before it's lost, and saved before approving", async ({
  page,
}, testInfo) => {
  const project = testInfo.project.name.toUpperCase();
  const mine = `E2E-S-${project}`;
  const renamed = `E2E Saved Shop ${project}`;
  await signIn(page);
  await page.goto("/invoices/review");
  const position = page.getByTestId("review-position");
  const invoiceNo = page.getByLabel("Invoice number");
  const merchant = page.getByLabel("Merchant", { exact: true });
  const approve = page.getByTestId("review-approve");
  await expect(position).toHaveText(/^\d+ of \d+$/);
  await expect(invoiceNo).not.toHaveValue("");

  // Without an edit, moving on asks nothing.
  const questions: string[] = [];
  const record = (dialog: { message: () => string; dismiss: () => Promise<void> }) => {
    questions.push(dialog.message());
    void dialog.dismiss();
  };
  page.on("dialog", record);
  const next = page.getByRole("button", { name: "Next", exact: true });
  const previous = page.getByRole("button", { name: "Previous", exact: true });
  while ((await invoiceNo.inputValue()) !== mine) {
    await expect(next).toBeEnabled();
    const at = await position.textContent();
    await next.click();
    await expect(position).not.toHaveText(at ?? "");
    await expect(invoiceNo).not.toHaveValue("");
  }
  expect(questions).toEqual([]);
  await expect(approve).toHaveText("Approve as is");

  // An edit turns "Approve as is" into "Save and approve".
  await merchant.fill(renamed);
  await expect(approve).toHaveText("Save and approve");

  // Moving on, or following a link, asks first; staying keeps the edit.
  const at = (await position.textContent()) ?? "";
  const move = (await previous.isEnabled()) ? previous : next;
  await move.click();
  await expect.poll(() => questions.length).toBe(1);
  await expect(position).toHaveText(at);
  await expect(invoiceNo).toHaveValue(mine);
  await expect(merchant).toHaveValue(renamed);

  await page.getByRole("link", { name: "Back to invoices" }).click();
  await expect.poll(() => questions.length).toBe(2);
  await expect(page).toHaveURL(/\/invoices\/review/);
  await expect(merchant).toHaveValue(renamed);
  expect(questions).toEqual([LEAVE_QUESTION, LEAVE_QUESTION]);
  page.off("dialog", record);

  // "Save and approve" keeps the edit and takes the invoice out of the queue.
  await approve.click();
  await expect(
    page.getByRole("status").filter({ hasText: /^Saved( and approved|\. Every check passes)\.$/ }),
  ).toBeVisible();

  await page.goto(`/invoices?q=${mine}`);
  const row = page.getByTestId("invoice-row").filter({ visible: true });
  await expect(row).toHaveCount(1);
  await expect(row).toContainText(renamed);
  await expect(row).not.toContainText("Needs review");
});

test("every category bar on the Overview has the same track width", async ({ page }) => {
  await signIn(page);
  await page.goto("/overview");
  const tracks = page.getByTestId("categories").getByTestId("bar-track");
  await expect(tracks.first()).toBeVisible();
  const widths = await tracks.evaluateAll((els) =>
    els.map((el) => Math.round(el.getBoundingClientRect().width)),
  );
  expect(widths.length).toBeGreaterThan(1);
  expect(new Set(widths).size).toBe(1);
});
