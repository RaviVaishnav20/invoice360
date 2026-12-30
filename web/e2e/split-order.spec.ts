import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// An upload holding several invoices on separate pages (S-34.11). `make e2e` seeds the E2E user
// with "e2e-split-order.pdf": an order PDF split into four parts, one per page, in an upload batch
// of its own. The Upload tab is narrowed to that batch so the other tests' uploads don't push it
// out of view; the rows and the panel come from the real API.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const FILENAME = "e2e-split-order.pdf";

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
  const res = await page.request.get("/api/documents?status=split&limit=100");
  const { items } = (await res.json()) as {
    items: { original_filename: string; batch_id: string }[];
  };
  const seeded = items.find((d) => d.original_filename === FILENAME);
  expect(seeded, "make e2e seeds the split order").toBeDefined();
  await page.route(
    (url) => url.pathname === "/api/batches",
    async (route) => {
      // The Upload tab polls: a request still in flight when the test ends throws here, and
      // would fail this test or the next. A list that is wrong fails the test's own checks.
      try {
        const response = await route.fetch();
        const body = (await response.json()) as { items: { id: string }[]; total: number };
        const kept = body.items.filter((b) => b.id === seeded!.batch_id);
        await route.fulfill({ response, json: { ...body, items: kept, total: kept.length } });
      } catch {
        // The test ended while this request was in flight.
      }
    },
  );
}

test("a split upload shows its parts, and each link opens its part", async ({ page }) => {
  await signIn(page);
  await onlyTheSeededBatch(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  const original = page
    .getByTestId("batch-document")
    .filter({ has: page.getByTestId("document-note").getByText("Split into 4 invoices") });
  await expect(original).toHaveCount(1);
  const links = original.getByTestId("split-part");
  await expect(links).toHaveText(["Page 1", "Page 2", "Page 3", "Page 4"]);
  // Each part is a row of its own, counted on its own.
  for (const n of [1, 2, 3, 4]) {
    await expect(
      page.getByTestId("document-note").getByText(`Part ${n} of 4 · page ${n}`),
    ).toBeVisible();
  }

  const panel = page.getByTestId("document-panel");
  for (const n of [1, 2, 3, 4]) {
    await original.getByRole("button", { name: `Open part ${n}, page ${n}` }).click();
    const bar = panel.getByTestId("split-bar");
    await expect(bar).toContainText(`Part ${n} of 4 · page ${n} of ${FILENAME}`);
    // The panel lives in the URL: the part's id is what it shows (S-34.10).
    await expect(page).toHaveURL(/[?&]doc=[0-9a-f-]+/);
    await page.keyboard.press("Escape");
    await expect(panel).toBeHidden();
  }

  // A part links back to the original, which lists every part.
  await original.getByRole("button", { name: "Open part 3, page 3" }).click();
  await panel.getByRole("button", { name: "View original" }).click();
  const bar = panel.getByTestId("split-bar");
  await expect(bar).toContainText(
    "Split into 4 invoices. Each one is read and counted on its own.",
  );
  await expect(bar.getByTestId("split-part")).toHaveCount(4);
  await bar.getByRole("button", { name: "Open part 2, page 2" }).click();
  await expect(panel.getByTestId("split-bar")).toContainText("Part 2 of 4 · page 2");
});
