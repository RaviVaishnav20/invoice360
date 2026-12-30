import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// Where a "password needed" document came from (S-34.2). `make e2e` seeds the E2E user with
// "e2e-locked-statement.pdf": a statement imported from Gmail, stopped at "Password needed", in a
// Gmail batch of its own, its account since disconnected (so no Gmail account is named). The
// Upload tab is narrowed to that batch so the other tests' uploads, running at the same time,
// don't push it out of view; the batch's documents and the panel come from the real API.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const FILENAME = "e2e-locked-statement.pdf";
const SENDER = "E2E Bank eStatements";
const ADDRESS = "estatements@e2ebank.example";
const SUBJECT = "Your E2E Bank statement is ready";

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
  const res = await page.request.get("/api/documents?status=password_needed&limit=100");
  const { items } = (await res.json()) as {
    items: { original_filename: string; batch_id: string }[];
  };
  const seeded = items.find((d) => d.original_filename === FILENAME);
  expect(seeded, "make e2e seeds the locked Gmail statement").toBeDefined();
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

test("a password-needed Gmail document names its sender and subject", async ({ page }) => {
  await signIn(page);
  await onlyTheSeededBatch(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  // The upload row: sender and date, then the subject.
  const row = page.getByTestId("batch-document").filter({ hasText: FILENAME });
  const source = row.getByTestId("document-source-email");
  await expect(source).toContainText(`From email · ${SENDER} · 12 Nov 2026`);
  await expect(source).toContainText(SUBJECT);

  // The panel's password prompt: the full sender, so the bank can be told, and the subject.
  await row.getByRole("button").click();
  const panel = page.getByTestId("document-panel");
  const prompt = panel.getByTestId("password-prompt");
  await expect(prompt.getByTestId("password-source")).toContainText(`${SENDER} <${ADDRESS}>`);
  await expect(prompt.getByTestId("password-source")).toContainText(SUBJECT);
  // Shown once: the panel leaves it to the prompt.
  await expect(panel.getByTestId("panel-source-email")).toHaveCount(0);
  await expect(panel.getByText(SUBJECT)).toHaveCount(1);
});
