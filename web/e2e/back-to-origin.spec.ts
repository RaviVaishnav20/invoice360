import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Back takes you where you came from (S-34.10). Uses the seeded data of `make e2e`:
// - "e2e-yearly-statement.pdf": a PDF of two card statements, January (adds up) and February
//   (doesn't), in an upload batch of its own (S-34.7);
// - "E2E Corner Shop": three invoices nobody edits (S-8.1);
// - "E2E-NEXT-<PROJECT>-1" and "-2": two invoices in review per project with a wrong total
//   (subtotal 100 + tax 5, printed 150), the first newer.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const YEARLY = "e2e-yearly-statement.pdf";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

/** Next.js keeps pages left behind in the page, hidden (`cacheComponents`): only the shown one. */
const backLink = (page: Page) => page.getByTestId("back-link").filter({ visible: true });

async function signIn(page: Page) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(USER_EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

/** Show only the yearly statement's batch on the Upload tab, so other uploads don't move it. */
async function onlyTheYearlyBatch(page: Page): Promise<void> {
  const res = await page.request.get("/api/documents?status=needs_review&limit=100");
  const { items } = (await res.json()) as {
    items: { original_filename: string; batch_id: string }[];
  };
  const seeded = items.find((d) => d.original_filename === YEARLY);
  expect(seeded, "make e2e seeds the yearly statement").toBeDefined();
  await page.route(
    (url) => url.pathname === "/api/batches",
    async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as { items: { id: string }[]; total: number };
      const kept = body.items.filter((b) => b.id === seeded!.batch_id);
      await route.fulfill({ response, json: { ...body, items: kept, total: kept.length } });
    },
  );
}

/** Thirty rows for the statement, the 27th not adding up, so it opens far down the list. */
async function withAFailingRow(page: Page): Promise<void> {
  await page.route(
    (url) => /^\/api\/statements\/[0-9a-f-]+$/.test(url.pathname),
    async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      const response = await route.fetch();
      const body = (await response.json()) as Record<string, unknown>;
      const transactions = Array.from({ length: 30 }, (_, i) => {
        const n = i + 1;
        return {
          id: `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`,
          row_no: n,
          page_no: 1,
          amount_page_no: 1,
          date: "2025-02-10",
          description: `E2E ROW ${n}`,
          debit: "10.00",
          credit: null,
          balance: n === 27 ? "999.00" : null,
          expected_balance: n === 27 ? "730.00" : null,
          check: n === 27 ? "failed" : "ok",
          counted: true,
        };
      });
      await route.fulfill({
        response,
        json: { ...body, editable: true, check_status: "failed", transactions },
      });
    },
  );
}

test("Upload → statement → Back returns to Upload with the same panel open", async ({ page }) => {
  await signIn(page);
  await onlyTheYearlyBatch(page);
  await withAFailingRow(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  await page.getByTestId("batch-document").filter({ hasText: YEARLY }).getByRole("button").click();
  const panel = page.getByTestId("document-panel");
  await expect(panel.getByTestId("document-panel-title")).toHaveText(YEARLY);
  await expect(page).toHaveURL(/\/upload\?doc=[0-9a-f-]+$/);
  const upload = page.url();

  await panel.getByRole("link", { name: "Review Feb 2025" }).click();
  await expect(page).toHaveURL(/\/statements\/[0-9a-f-]+\?from=%2Fupload%3Fdoc%3D/);

  // It opens at the row that doesn't add up: chosen, open to edit, in view.
  const failing = page.locator('[data-testid="statement-row"][data-check="failed"]');
  await expect(failing).toHaveAttribute("aria-selected", "true");
  await expect(failing).toBeInViewport();
  await expect(page.getByRole("button", { name: "Cancel" })).toBeVisible();

  const back = backLink(page);
  await expect(back).toHaveText("Back to upload");
  await back.click();
  await expect(page).toHaveURL(upload);
  await expect(panel.getByTestId("document-panel-title")).toHaveText(YEARLY);
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("a statement opened from a notification or a new tab goes back to its home tab", async ({
  page,
}) => {
  await signIn(page);
  await onlyTheYearlyBatch(page);
  await page.goto("/upload");
  await page.getByTestId("batch-document").filter({ hasText: YEARLY }).getByRole("button").click();
  const link = page.getByTestId("document-panel").getByRole("link", { name: "View Jan 2025" });
  const href = (await link.getAttribute("href")) ?? "";
  await page.goto(href.split("?")[0]);
  const back = backLink(page);
  await expect(back).toHaveText("Back to accounts and statements");
  await expect(back).toHaveAttribute("href", "/accounts");
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("Invoices filtered and scrolled → invoice → Back keeps both", async ({ page }) => {
  await signIn(page);
  // Short, so the three invoices of the list are enough to scroll.
  await page.setViewportSize({ width: page.viewportSize()?.width ?? 1280, height: 420 });
  await page.goto("/invoices?q=corner+shop&category=grocery");
  const rows = page.getByTestId("invoice-row");
  await expect(rows).toHaveCount(2);

  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
  const scrolled = await page.evaluate(() => window.scrollY);
  const list = page.url();

  await rows.last().getByTestId("invoice-link").click();
  await expect(page).toHaveURL(/\/invoices\/[0-9a-f-]+\?from=%2Finvoices%3F/);
  const back = backLink(page);
  await expect(back).toHaveText("Back to invoices");
  await back.click();

  await expect(page).toHaveURL(list);
  await expect(page.getByLabel("Search")).toHaveValue("corner shop");
  await expect(rows).toHaveCount(2);
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThanOrEqual(scrolled - 2);
});

test("Next to fix opens the next invoice to review", async ({ page }, testInfo) => {
  const mine = `E2E-NEXT-${testInfo.project.name.toUpperCase()}`;
  await signIn(page);
  await page.goto(`/invoices?q=${mine}&status=needs_review`);
  const rows = page.getByTestId("invoice-row");
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toContainText(`${mine}-1`);
  const list = page.url();
  await rows.first().getByTestId("invoice-link").click();

  const shown = { visible: true } as const;
  const invoiceNo = page.getByLabel("Invoice number").filter(shown);
  const total = page.getByLabel("Total", { exact: true }).filter(shown);
  const save = page.getByTestId("invoice-save").filter(shown);
  const saved = page.getByRole("status").filter({ hasText: /^Saved\.$/, visible: true });
  const next = page.getByTestId("next-to-fix").filter(shown);

  await expect(invoiceNo).toHaveValue(`${mine}-1`);
  await expect(next).toHaveCount(0); // only once it's fixed
  await total.fill("105.00");
  await save.click();
  await expect(saved).toBeVisible();
  await next.click();

  await expect(invoiceNo).toHaveValue(`${mine}-2`);
  await expect(backLink(page)).toHaveText("Back to invoices");
  await expect(next).toHaveCount(0);
  await total.fill("105.00");
  await save.click();
  await expect(saved).toBeVisible();
  await next.click();
  await expect(page.getByRole("status").filter({ hasText: "Nothing left to fix." })).toBeVisible();

  // Back still goes to the list it all started from.
  await backLink(page).click();
  await expect(page).toHaveURL(list);
  await expect(page.getByText("No invoices match these filters.")).toBeVisible();
});
