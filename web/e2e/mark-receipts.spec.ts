import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// A photo of several receipts whose boxes couldn't be told (S-34.12). `make e2e` seeds the E2E
// user with "e2e-two-receipts-<project>.jpg" per Playwright project: a made-up photo of two
// receipts on a table, waiting in "Needs review" for its receipts to be marked, in an upload batch
// of its own. The Upload tab is narrowed to that batch; the boxes, the crops and the rows come
// from the real API.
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

/** Show only the seeded photo's batch on the Upload tab. */
async function onlyTheSeededBatch(page: Page, filename: string): Promise<void> {
  const res = await page.request.get("/api/documents?status=needs_review&limit=100");
  const { items } = (await res.json()) as {
    items: { original_filename: string; batch_id: string }[];
  };
  const seeded = items.find((d) => d.original_filename === filename);
  expect(seeded, "make e2e seeds the photo of two receipts").toBeDefined();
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

/** Drag from one point to another, each in fractions of the element's box. */
async function drag(
  page: Page,
  box: { x: number; y: number; width: number; height: number },
  from: [number, number],
  to: [number, number],
) {
  await page.mouse.move(box.x + box.width * from[0], box.y + box.height * from[1]);
  await page.mouse.down();
  await page.mouse.move(
    box.x + box.width * ((from[0] + to[0]) / 2),
    box.y + box.height * ((from[1] + to[1]) / 2),
    { steps: 4 },
  );
  await page.mouse.move(box.x + box.width * to[0], box.y + box.height * to[1], { steps: 4 });
  await page.mouse.up();
}

test("drawing two boxes on a photo makes two parts, each its own crop", async ({ page }, info) => {
  // Draws, crops on the server and opens each part: more steps than the default 30s allows on a
  // busy machine.
  test.setTimeout(90_000);
  const filename = `e2e-two-receipts-${info.project.name}.jpg`;
  await signIn(page);
  await onlyTheSeededBatch(page, filename);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  const row = page.getByTestId("batch-document").filter({ hasText: filename });
  await expect(row.getByTestId("document-reason")).toHaveText(
    "Several receipts here. Mark each one to read it on its own",
  );
  await row.getByRole("button", { name: new RegExp(filename) }).click();

  const panel = page.getByTestId("document-panel");
  await panel.getByRole("button", { name: "Mark the receipts" }).click();
  const marker = panel.getByTestId("receipt-marker");
  const photo = marker.getByRole("img", { name: "The photo to mark" });
  await expect(photo).toHaveJSProperty("complete", true);
  await expect.poll(() => photo.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(1800);
  await expect(marker.getByRole("button", { name: "Save 0 receipts" })).toBeDisabled();

  const area = await marker.getByTestId("receipt-page").boundingBox();
  expect(area).not.toBeNull();
  // The right receipt first: they are numbered as they are read, left to right.
  await drag(page, area!, [0.55, 0.1], [0.95, 0.9]);
  await drag(page, area!, [0.05, 0.1], [0.45, 0.9]);
  // A tap draws nothing.
  await page.mouse.click(area!.x + area!.width * 0.5, area!.y + area!.height * 0.05);
  const boxes = marker.getByTestId("receipt-box");
  await expect(boxes).toHaveCount(2);
  await expect(boxes.nth(0)).toHaveAttribute("aria-label", "Receipt 2");
  await expect(boxes.nth(1)).toHaveAttribute("aria-label", "Receipt 1");

  await marker.getByRole("button", { name: "Save 2 receipts" }).click();
  const bar = panel.getByTestId("split-bar");
  await expect(bar).toContainText(
    "Split into 2 invoices. Each one is read and counted on its own.",
  );
  const links = bar.getByTestId("split-part");
  await expect(links).toHaveText(["Receipt 1", "Receipt 2"]);
  await expect(panel.getByRole("button", { name: "Mark the receipts" })).toBeVisible();

  // The Upload tab shows the split, and each receipt as a row of its own.
  // Its crops keep its file name, so the original is the row saying what it became.
  const original = page
    .getByTestId("batch-document")
    .filter({ has: page.getByTestId("document-note").getByText("Split into 2 invoices") });
  await expect(original).toHaveCount(1);
  await expect(original).toContainText(filename);
  for (const n of [1, 2]) {
    await expect(
      page.getByTestId("document-note").getByText(`Receipt ${n} of 2`, { exact: true }),
    ).toBeVisible();
  }

  // Each link opens its part, showing its own crop: one receipt, standing up.
  for (const n of [1, 2]) {
    await panel
      .getByTestId("split-bar")
      .getByRole("button", { name: `Open part ${n}, receipt ${n}` })
      .click();
    await expect(panel.getByTestId("split-bar")).toContainText(
      `Receipt ${n} of 2 from ${filename}`,
    );
    const crop = panel.locator("img").first();
    await expect
      .poll(() =>
        crop.evaluate(
          (img: HTMLImageElement) => img.naturalHeight > img.naturalWidth && img.naturalWidth > 0,
        ),
      )
      .toBe(true);
    if (n === 1) await panel.getByRole("button", { name: "View original" }).click();
  }
});
