import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Statements joined in one PDF (S-34.7). `make e2e` seeds the E2E user with
// "e2e-yearly-statement.pdf": a card statement PDF holding two monthly statements, January (adds
// up) and February (doesn't), in an upload batch of its own. The Upload tab is narrowed to that
// batch so the other tests' uploads don't push it out of view; the panel comes from the real API.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const FILENAME = "e2e-yearly-statement.pdf";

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

/** Show only the seeded document's batch on the Upload tab. */
async function onlyTheSeededBatch(page: Page): Promise<void> {
  const res = await page.request.get("/api/documents?status=needs_review&limit=100");
  const { items } = (await res.json()) as {
    items: { original_filename: string; batch_id: string }[];
  };
  const seeded = items.find((d) => d.original_filename === FILENAME);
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

test("a PDF holding two statements links to each month", async ({ page }) => {
  await signIn(page);
  await onlyTheSeededBatch(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  const row = page.getByTestId("batch-document").filter({ hasText: FILENAME });
  await row.getByRole("button").click();
  const bar = page.getByTestId("document-panel").getByTestId("statement-bar");
  await expect(bar).toContainText("2 statements in this PDF.");
  await expect(bar).toContainText("Check the marked months.");
  const parts = bar.getByTestId("statement-part");
  await expect(parts).toHaveText(["Jan 2025", "Feb 2025"]);
  await expect(bar.getByRole("link", { name: "Review Feb 2025" })).toBeVisible();

  await bar.getByRole("link", { name: "View Jan 2025" }).click();
  // Carrying the Upload tab with its open panel, for Back (S-34.10).
  await expect(page).toHaveURL(/\/statements\/[0-9a-f-]+\?from=%2Fupload%3Fdoc%3D/);
});
