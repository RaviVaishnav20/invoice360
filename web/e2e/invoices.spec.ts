import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";
import { closeFilters, filterFields } from "./filters";

// The invoice list (S-8.1). `make e2e` seeds the E2E user with three invoices from
// "E2E Corner Shop" (app.cli E2E_INVOICES): E2E-1 grocery 42.50, E2E-2 dining 118.00 (needs
// review), E2E-3 grocery 7.25. Other specs may add invoices, so each check searches for the shop.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const SHOP = "E2E Corner Shop";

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

test("lists, searches, filters and sorts invoices", async ({ page }, testInfo) => {
  await signIn(page);
  await page.goto("/invoices");
  await expect(page.getByRole("heading", { name: "Invoices" })).toBeVisible();
  await expect(page.getByTestId("needs-review-badge")).toBeVisible();

  const rows = page.getByTestId("invoice-row").filter({ visible: true });
  await page.getByLabel("Search").fill("corner shop");
  await expect(page).toHaveURL(/q=corner\+shop/);
  await expect(rows).toHaveCount(3);
  // Newest first.
  await expect(rows.first()).toContainText("E2E-3");
  await expect(rows.first()).toContainText("AED 7.25");
  await expect(rows.first()).toContainText(SHOP);

  // Filters combine with the search. Categories have the Overview's names (S-35.8).
  let fields = await filterFields(page);
  await fields.getByLabel("Category").selectOption("Groceries");
  await expect(rows).toHaveCount(2);
  await fields.getByLabel("Status").selectOption("needs_review");
  await expect(page.getByText("No invoices match these filters.")).toBeVisible();
  await fields.getByLabel("Category").selectOption("");
  await closeFilters(page);
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("E2E-2");
  await expect(rows.first()).toContainText("Needs review");

  // Sorting by total: smallest first, then largest first (S-34.13).
  await page.getByRole("button", { name: "Clear filters" }).click();
  await expect(page).not.toHaveURL(/q=/);
  await page.getByLabel("Search").fill("corner shop");
  await expect(page).toHaveURL(/q=corner\+shop/);
  await expect(rows).toHaveCount(3);
  // Phones sort from a list, as they have no column headers (S-35.7).
  const phone = testInfo.project.name === "phone";
  const sortBy = async (choice: "total:asc" | "total:desc") => {
    if (phone) {
      fields = await filterFields(page);
      await fields.getByLabel("Sort").selectOption(choice);
      await closeFilters(page);
    } else await page.getByRole("button", { name: "Total" }).click();
  };
  await sortBy("total:asc");
  await expect(page).toHaveURL(/sort=total&order=asc/);
  await expect(rows.first()).toContainText("AED 7.25");
  await sortBy("total:desc");
  await expect(page).toHaveURL(/sort=total&order=desc/);
  await expect(rows.first()).toContainText("AED 118.00");
  await expect(rows.last()).toContainText("AED 7.25");

  // The filtered list survives a reload.
  await page.reload();
  await expect(page.getByLabel("Search")).toHaveValue("corner shop");
  await expect(rows.first()).toContainText("AED 118.00");
});

// Invoice detail and editing (S-8.2). `make e2e` seeds "E2E Review Shop" invoice E2E-R1: subtotal
// 100 + tax 5, but a printed total of 150, so it needs review. Only the desktop run edits it: the
// projects share the seeded data and may run at the same time.
test("fixes a flagged total and the invoice is processed", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "edits shared seed data; desktop only");
  await signIn(page);
  await page.goto("/invoices?q=review+shop");
  const rows = page.getByTestId("invoice-row").filter({ visible: true });
  await expect(rows).toHaveCount(1);
  await rows.first().getByTestId("invoice-link").click();

  await expect(page).toHaveURL(/\/invoices\/[0-9a-f-]+\?from=/);
  await expect(page.getByTestId("invoice-title")).toHaveText("E2E Review Shop");
  // It needs review, so it opens ready to edit (S-35.7).
  const heading = page.getByTestId("invoice-heading");
  await expect(heading.getByTestId("status-chip")).toHaveText("Needs review");
  await expect(page.getByTestId("invoice-edit")).toHaveCount(0);
  await expect(page.getByTestId("invoice-problems")).toContainText("Total");
  const total = page.getByLabel("Total", { exact: true });
  await expect(total).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByLabel("Line 1 description")).toHaveValue("RICE 5KG");

  const save = page.getByTestId("invoice-save");
  await expect(save).toBeDisabled();
  await total.fill("105.00");
  await save.click();

  // By its text: in development the Next.js badge ("Compiling…") is a status too.
  await expect(page.getByRole("status").filter({ hasText: /^Saved\.$/ })).toBeVisible();
  await expect(heading.getByTestId("status-chip")).toHaveText("Done");
  await expect(page.getByTestId("invoice-problems")).toHaveCount(0);
  await expect(heading).toContainText("Reviewed");
  // Processed now, so it's back to reading: no form until Edit.
  await expect(page.getByTestId("invoice-form")).toHaveCount(0);
  await page.getByTestId("invoice-edit").click();
  await expect(page.getByLabel("Total", { exact: true })).not.toHaveAttribute("aria-invalid");

  // Back to the list, with its search.
  await page.getByRole("link", { name: "Back to invoices" }).click();
  await expect(page).toHaveURL(/\/invoices\?q=review\+shop/);
  await expect(rows.first()).toContainText("Done");
});

test("the detail page shows the invoice, then the document, on a phone", async ({
  page,
}, testInfo) => {
  test.skip(testInfo.project.name !== "phone", "phone layout only");
  await signIn(page);
  await page.goto("/invoices?q=corner+shop");
  const rows = page.getByTestId("invoice-row").filter({ visible: true });
  await expect(rows).toHaveCount(3);
  await rows.first().getByTestId("invoice-link").click();

  await expect(page.getByTestId("invoice-title")).toHaveText("E2E Corner Shop");
  await expect(page.getByRole("region", { name: "Document" })).toBeVisible();
  await expect(page.getByTestId("invoice-fields")).toContainText("E2E-3");
  await expect(page.getByText("Groceries E2E-3")).toBeVisible();
  await page.getByTestId("invoice-edit").click();
  await expect(page.getByLabel("Invoice number")).toHaveValue("E2E-3");
  await expect(page.getByTestId("invoice-save")).toBeDisabled();
});

// The review queue (S-8.3). `make e2e` seeds the E2E admin with one invoice in review
// ("E2E Review Shop", E2E-R1); approving it empties their queue.
test("an admin approves the last invoice in review", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "approves shared seed data; desktop only");
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill("e2e-admin@example.com");
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  await page.goto("/invoices");
  await page.getByTestId("needs-review-badge").click();
  // It carries the list as `from`, so its Back returns there (S-34.10).
  await expect(page).toHaveURL(/\/invoices\/review\?from=%2Finvoices$/);
  await expect(page.getByRole("heading", { name: "Review", exact: true })).toBeVisible();
  await expect(page.getByTestId("review-position")).toHaveText("1 of 1");
  await expect(page.getByTestId("invoice-title")).toHaveText("E2E Review Shop");
  await expect(page.getByTestId("invoice-problems")).toContainText("Total");

  // Admins can read it again with another provider (not clicked: tests never call AI).
  await page.getByTestId("review-reprocess").click();
  await expect(page.getByRole("menuitem", { name: "GPT" })).toBeVisible();
  await expect(page.getByRole("menuitem", { name: "Claude" })).toBeVisible();
  await page.keyboard.press("Escape");

  await page.getByTestId("review-approve").click();
  await expect(page.getByTestId("review-done")).toContainText("All caught up");
  await page.goto("/invoices");
  await expect(page.getByTestId("needs-review-badge")).toHaveCount(0);
});

test("a user goes through the queue without the reprocess menu", async ({ page }) => {
  await signIn(page);
  await page.goto("/invoices/review");
  await expect(page.getByTestId("review-toolbar")).toBeVisible();
  await expect(page.getByTestId("review-position")).toHaveText(/^1 of \d+$/);
  await expect(page.getByTestId("review-approve")).toBeVisible();
  await expect(page.getByTestId("review-reprocess")).toHaveCount(0);
});

// Deleting an invoice, for example one imported twice from Gmail. `make e2e` seeds "E2E Delete
// Shop" with one invoice per project (E2E-D-DESKTOP, E2E-D-PHONE), so each run deletes its own.
test("deletes an invoice after asking, and the list no longer shows it", async ({
  page,
}, testInfo) => {
  const mine = `E2E-D-${testInfo.project.name.toUpperCase()}`;
  await signIn(page);
  await page.goto(`/invoices?q=${mine}`);
  const rows = page.getByTestId("invoice-row").filter({ visible: true });
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("E2E Delete Shop");
  await rows.first().getByTestId("invoice-link").click();
  await expect(page).toHaveURL(/\/invoices\/[0-9a-f-]+\?from=/);
  const remove = page.getByTestId("invoice-delete");

  // Cancelling the question keeps it.
  page.once("dialog", (dialog) => {
    expect(dialog.message()).toBe(
      "Delete the invoice from E2E Delete Shop for AED 64.00 and its file? It stops counting in your spending. This can't be undone.",
    );
    void dialog.dismiss();
  });
  await remove.click();
  await expect(remove).toHaveText("Delete invoice");
  await expect(remove).toBeEnabled();
  await expect(page).toHaveURL(/\/invoices\/[0-9a-f-]+\?from=/);

  page.once("dialog", (dialog) => void dialog.accept());
  await remove.click();

  // Back to the list it came from, without it, also after a reload.
  await expect(page).toHaveURL(new RegExp(`/invoices\\?q=${mine}$`));
  await expect(page.getByText("No invoices match these filters.")).toBeVisible();
  await page.reload();
  await expect(page.getByText("No invoices match these filters.")).toBeVisible();
});

// Deleting from the review queue (S-34.1). `make e2e` seeds "E2E Delete Shop" with one invoice in
// review per project (E2E-Q-DESKTOP, E2E-Q-PHONE), the oldest in the queue, so each run deletes its
// own. The queue is shared with other tests, so the run steps through it to its own invoice.
test("deletes an invoice from the review queue after asking", async ({ page }, testInfo) => {
  const mine = `E2E-Q-${testInfo.project.name.toUpperCase()}`;
  await signIn(page);
  await page.goto("/invoices/review");
  const position = page.getByTestId("review-position");
  const invoiceNo = page.getByLabel("Invoice number");
  await expect(position).toHaveText(/^1 of \d+$/);
  await expect(invoiceNo).not.toHaveValue("");
  const next = page.getByRole("button", { name: "Next", exact: true });
  while ((await invoiceNo.inputValue()) !== mine) {
    await expect(next).toBeEnabled();
    const at = await position.textContent();
    await next.click();
    await expect(position).not.toHaveText(at ?? "");
    await expect(invoiceNo).not.toHaveValue("");
  }
  const at = (await position.textContent()) ?? "";
  const [, index, total] = /^(\d+) of (\d+)$/.exec(at) ?? [];
  const remove = page.getByTestId("review-delete");

  // Cancelling the question keeps it.
  page.once("dialog", (dialog) => {
    expect(dialog.message()).toBe(
      "Delete the invoice from E2E Delete Shop for AED 64.00 and its file? It stops counting in your spending. This can't be undone.",
    );
    void dialog.dismiss();
  });
  await remove.click();
  await expect(remove).toBeEnabled();
  await expect(position).toHaveText(at);
  await expect(invoiceNo).toHaveValue(mine);

  // Deleting moves on to the next one, and the count goes down.
  page.once("dialog", (dialog) => void dialog.accept());
  await remove.click();
  await expect(page.getByRole("status").filter({ hasText: /^Deleted\.$/ })).toBeVisible();
  const left = Number(total) - 1;
  if (left === 0) {
    await expect(page.getByTestId("review-done")).toContainText("All caught up");
  } else {
    const shown = Math.min(Number(index), left);
    await expect(position).toHaveText(`${shown} of ${left}`);
    await expect(invoiceNo).not.toHaveValue(mine);
  }

  // Gone from the Invoices list, also after a reload.
  await page.goto(`/invoices?q=${mine}`);
  await expect(page.getByText("No invoices match these filters.")).toBeVisible();
  await page.reload();
  await expect(page.getByText("No invoices match these filters.")).toBeVisible();
});

// Stopped documents on the Invoices tab (S-34.6). `make e2e` seeds a Gmail statement waiting for
// its password from "E2E Bank eStatements" (S-34.2); it has no invoice, but the Status filter finds
// it, and it opens the document panel with its password prompt. Read only: both projects run it.
test("filters stopped documents and opens one", async ({ page }) => {
  await signIn(page);
  await page.goto("/invoices");
  await (await filterFields(page)).getByLabel("Status").selectOption("password_needed");
  await expect(page).toHaveURL(/status=password_needed/);
  await closeFilters(page);
  await page.getByLabel("Search").fill("E2E Bank");
  await expect(page).toHaveURL(/q=E2E\+Bank/);
  const rows = page.getByTestId("invoice-row").filter({ visible: true });
  await expect(rows).toHaveCount(1);
  const row = rows.first();
  await expect(row).toHaveAttribute("data-kind", "document");
  await expect(row).toContainText("E2E Bank eStatements");
  await expect(row).toContainText("Your E2E Bank statement is ready");
  await expect(row.getByTestId("status-chip")).toHaveText("Password needed");

  await row.getByTestId("document-link").click();
  const panel = page.getByTestId("document-panel");
  await expect(panel).toBeVisible();
  await expect(panel.getByTestId("status-chip")).toHaveText("Password needed");
});

// Acting on several rows (S-34.6). `make e2e` seeds per project invoices E2E-BULK-<P>-1 and -2
// and a failed document "e2e-bulk-<p>-failed.jpg" (one search finds all three), and
// E2E-BULK-APPROVE-<P> in review, so the desktop and phone runs each change their own.
test("deletes several rows at once after asking", async ({ page }, testInfo) => {
  const mine = `bulk-${testInfo.project.name}`;
  await signIn(page);
  await page.goto(`/invoices?q=${mine}`);
  const rows = page.getByTestId("invoice-row").filter({ visible: true });
  await expect(rows).toHaveCount(3);
  const failed = page
    .locator("[data-testid=invoice-row][data-kind=document]")
    .filter({ visible: true });
  await expect(failed).toHaveCount(1);
  await expect(failed).toContainText(`e2e-${mine}-failed.jpg`);
  await expect(failed.getByTestId("status-chip")).toHaveText("Failed");
  await expect(page.getByTestId("invoice-actions")).toHaveCount(0); // nothing ticked yet

  // Tick one, then the whole page.
  await rows.first().getByTestId("row-select").check();
  await expect(page.getByTestId("selected-count")).toHaveText("1 selected");
  // Phones have no table header: "Select all" ticks the page there (S-35.7).
  if (testInfo.project.name === "phone")
    await page.getByRole("button", { name: "Select all" }).click();
  else await page.getByTestId("select-page").check();
  await expect(page.getByTestId("selected-count")).toHaveText("3 selected");
  const remove = page.getByRole("button", { name: "Delete 3 selected" });

  // Cancelling the question keeps them, still ticked.
  page.once("dialog", (dialog) => {
    expect(dialog.message()).toBe(
      "Delete 3 documents and their files? They stop counting in your spending. This can't be undone.",
    );
    void dialog.dismiss();
  });
  await remove.click();
  await expect(rows).toHaveCount(3);
  await expect(page.getByTestId("selected-count")).toHaveText("3 selected");

  page.once("dialog", (dialog) => void dialog.accept());
  await remove.click();
  await expect(page.getByTestId("invoice-notice")).toHaveText("Deleted 3 documents.");
  await expect(page.getByText("No invoices match these filters.")).toBeVisible();
  await page.reload();
  await expect(page.getByText("No invoices match these filters.")).toBeVisible();
});

test("approves invoices in review from the action bar", async ({ page }, testInfo) => {
  const mine = `E2E-BULK-APPROVE-${testInfo.project.name.toUpperCase()}`;
  await signIn(page);
  await page.goto(`/invoices?q=${mine}`);
  const rows = page.getByTestId("invoice-row").filter({ visible: true });
  await expect(rows).toHaveCount(1);
  await expect(rows.first().getByTestId("status-chip")).toHaveText("Needs review");
  await rows.first().getByTestId("row-select").check();
  await page.getByRole("button", { name: "Approve 1 as is" }).click();
  await expect(page.getByTestId("invoice-notice")).toHaveText("Approved 1 invoice.");
  await expect(rows.first().getByTestId("status-chip")).toHaveText("Done");
  await expect(page.getByTestId("invoice-actions")).toHaveCount(0); // ticks are cleared
});
