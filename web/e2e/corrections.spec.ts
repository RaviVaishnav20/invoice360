import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Corrections that stay (S-36.6). `make e2e` seeds the E2E user with "e2e-corrected-1.jpg" and
// "e2e-corrected-2.jpg": two photos of one receipt in an upload batch of their own, with a
// "Merge?" suggestion between them, the first with a corrected total. Merging reads it again and
// replaces the correction, so the app asks first. The test only says no, so nothing is read and
// both projects can run it. The Upload tab is narrowed to that batch; the rest is the real API.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const FILENAME = "e2e-corrected-1.jpg";
const QUESTION =
  "Read it again? Your corrections are replaced by the new reading, and it goes back to Review.";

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

/** The seeded batch's id: other tests add processed documents, so it is looked for page by page. */
async function seededBatch(page: Page): Promise<string> {
  for (let offset = 0; offset < 1000; offset += 100) {
    const res = await page.request.get(
      `/api/documents?status=processed&limit=100&offset=${offset}`,
    );
    const { items } = (await res.json()) as {
      items: { original_filename: string; batch_id: string }[];
    };
    const seeded = items.find((d) => d.original_filename === FILENAME);
    if (seeded) return seeded.batch_id;
    if (items.length < 100) break;
  }
  throw new Error("make e2e seeds the corrected receipt");
}

/** Show only the seeded batch on the Upload tab. */
async function onlyTheSeededBatch(page: Page, batchId: string): Promise<void> {
  await page.route(
    (url) => url.pathname === "/api/batches",
    async (route) => {
      // The Upload tab polls: a request still in flight when the test ends throws here.
      try {
        const response = await route.fetch();
        const body = (await response.json()) as { items: { id: string }[]; total: number };
        const kept = body.items.filter((b) => b.id === batchId);
        await route.fulfill({ response, json: { ...body, items: kept, total: kept.length } });
      } catch {
        // The test ended while this request was in flight.
      }
    },
  );
}

test("merging a corrected invoice asks first, and saying no reads nothing", async ({ page }) => {
  await signIn(page);
  const batchId = await seededBatch(page);
  await onlyTheSeededBatch(page, batchId);
  const merges: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().includes("/suggestions/")) {
      merges.push(request.url());
    }
  });
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  const batch = page.locator(`[data-batch-id="${batchId}"]`);
  const toggle = batch.locator("> button[aria-expanded]");
  if ((await toggle.getAttribute("aria-expanded")) !== "true") await toggle.click();
  const suggestion = batch.getByTestId("merge-suggestion");
  await expect(suggestion).toHaveCount(1);

  const asked: string[] = [];
  page.once("dialog", (dialog) => {
    asked.push(dialog.message());
    void dialog.dismiss();
  });
  await suggestion.getByRole("button", { name: "Merge" }).click();

  await expect.poll(() => asked).toEqual([QUESTION]);
  expect(merges).toEqual([]); // said no: nothing was sent, nothing read again
  await expect(suggestion).toHaveCount(1);
  await expect(suggestion.getByRole("button", { name: "Merge" })).toBeEnabled();
});
