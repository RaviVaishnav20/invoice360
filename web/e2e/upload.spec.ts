import { randomBytes } from "node:crypto";
import { deflateSync } from "node:zlib";

import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// The images are made here, with random pixels, so every run uploads new files: nothing from
// evals/private/ is needed and duplicates of earlier runs don't get in the way.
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

const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function crc32(data: Buffer): number {
  let c = 0xffffffff;
  for (const byte of data) c = CRC_TABLE[(c ^ byte) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function chunk(type: string, data: Buffer): Buffer {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length);
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body));
  return Buffer.concat([length, body, crc]);
}

/** A valid square RGB PNG with random pixels. Under 300px a side, the quality check refuses it. */
function randomPng(size = 16): Buffer {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(size, 0);
  header.writeUInt32BE(size, 4);
  header.set([8, 2, 0, 0, 0], 8); // 8-bit, RGB, default compression, filter and interlace
  const rows = Buffer.concat(
    Array.from({ length: size }, () => Buffer.concat([Buffer.from([0]), randomBytes(size * 3)])),
  );
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", header),
    chunk("IDAT", deflateSync(rows)),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

/** Open the batch's documents, unless they're open already. */
async function openBatch(page: Page, batchId: string) {
  const toggle = page.locator(`[data-batch-id="${batchId}"] > button[aria-expanded]`);
  await expect(toggle).toBeVisible();
  if ((await toggle.getAttribute("aria-expanded")) !== "true") await toggle.click();
}

const tag = () => randomBytes(4).toString("hex");
const picker = (page: Page) => page.getByLabel("Choose files");

test("uploading 2 images lists both in their batch", async ({ page }) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  const names = [`receipt-${tag()}.png`, `invoice-${tag()}.png`];
  await picker(page).setInputFiles(
    names.map((name) => ({ name, mimeType: "image/png", buffer: randomPng() })),
  );

  const rows = page.getByTestId("upload-row");
  for (const name of names) {
    await expect(rows.filter({ hasText: name })).toHaveAttribute("data-outcome", "stored");
    await expect(rows.filter({ hasText: name })).toContainText("Uploaded");
  }

  const recent = page.getByTestId("batch-document");
  for (const name of names) {
    const entry = recent.filter({ hasText: name });
    await expect(entry).toBeVisible();
    await expect(entry.locator("img")).toHaveJSProperty("complete", true);
  }

  // Still there after a reload: they were stored, not just shown. Other tests upload as the same
  // user meanwhile, so this batch may no longer be the newest one, which opens by itself.
  const batchId = await page
    .getByTestId("batch")
    .filter({ has: recent.filter({ hasText: names[0] }) })
    .getAttribute("data-batch-id");
  await page.reload();
  await openBatch(page, batchId ?? "");
  for (const name of names) await expect(recent.filter({ hasText: name })).toBeVisible();
});

test("the status chip moves through the stages to a result without a reload", async ({ page }) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
  // Gone if the page loads again: the chip must change by live updates alone.
  await page.evaluate(() => ((window as unknown as Record<string, boolean>).__noReload = true));

  const name = `live-${tag()}.png`;
  // Every label this document's chip shows, in order, however briefly it shows it.
  await page.evaluate((name) => {
    const seen: string[] = [];
    (window as unknown as Record<string, string[]>).__chipLabels = seen;
    new MutationObserver(() => {
      const row = Array.from(document.querySelectorAll('[data-testid="batch-document"]')).find(
        (r) => r.textContent?.includes(name),
      );
      const text = row?.querySelector('[data-testid="status-chip"]')?.textContent ?? "";
      if (text && seen[seen.length - 1] !== text) seen.push(text);
    }).observe(document.body, { subtree: true, childList: true, characterData: true });
  }, name);
  // Large enough to pass the quality check (S-6.1).
  await picker(page).setInputFiles({ name, mimeType: "image/png", buffer: randomPng(640) });
  const chip = page
    .getByTestId("batch-document")
    .filter({ hasText: name })
    .getByTestId("status-chip");

  // The e2e stack's fake AI provider (LLM_FAKE, S-36.11) reads every picture as the same small
  // grocery receipt, whose totals add up, taking a second per call as a model would: the chip
  // must reach "Done" by live updates alone, showing at least one stage on the way.
  await expect(chip).toHaveText("Done", { timeout: 30_000 });
  const labels = await page.evaluate(
    () => (window as unknown as Record<string, string[]>).__chipLabels,
  );
  expect(
    labels.some((l) => /Preparing|Checking quality|Classifying|Reading|Checking totals/.test(l)),
  ).toBe(true);
  expect(await page.evaluate(() => (window as unknown as Record<string, boolean>).__noReload)).toBe(
    true,
  );
});

test("the same image again shows 'Already uploaded'", async ({ page }) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  // Large enough to pass the quality check, so the first never stops as unclear: an exact copy of
  // an unclear (or failed) document runs it again instead of being a duplicate (S-34.14).
  const image = randomPng(640);
  const first = `photo-${tag()}.png`;
  const again = `photo-${tag()}-again.png`;
  await picker(page).setInputFiles({ name: first, mimeType: "image/png", buffer: image });
  const rows = page.getByTestId("upload-row");
  await expect(rows.filter({ hasText: first })).toHaveAttribute("data-outcome", "stored");

  await picker(page).setInputFiles({ name: again, mimeType: "image/png", buffer: image });
  const row = rows.filter({ hasText: again });
  await expect(row).toHaveAttribute("data-outcome", "duplicate");
  await expect(row).toContainText("Already uploaded");
});

test("a .docx is rejected with a friendly message", async ({ page }) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  const name = `letter-${tag()}.docx`;
  // A .docx is a ZIP file.
  const buffer = Buffer.concat([Buffer.from("PK\x03\x04", "binary"), randomBytes(64)]);
  await picker(page).setInputFiles({
    name,
    mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    buffer,
  });
  const row = page.getByTestId("upload-row").filter({ hasText: name });
  await expect(row).toHaveAttribute("data-outcome", "rejected");
  await expect(row).toContainText("Not a supported file type");
  await expect(page.getByTestId("batch-document").filter({ hasText: name })).toHaveCount(0);
});

test("a picture too small to read stops with a reason the user can act on", async ({ page }) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  const name = `tiny-${tag()}.png`;
  await picker(page).setInputFiles({ name, mimeType: "image/png", buffer: randomPng(16) });
  const row = page.getByTestId("batch-document").filter({ hasText: name });
  await expect(row.getByTestId("status-chip")).toHaveText("Unclear image", { timeout: 30_000 });
  await expect(row.getByTestId("document-reason")).toHaveText(
    "Too small — move closer or upload a larger image",
  );
});

test("an unclear photo can be replaced from the document panel, keeping the document", async ({
  page,
}) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  const name = `tiny-${tag()}.png`;
  await picker(page).setInputFiles({ name, mimeType: "image/png", buffer: randomPng(16) });
  const row = page.getByTestId("batch-document").filter({ hasText: name });
  await expect(row.getByTestId("status-chip")).toHaveText("Unclear image", { timeout: 30_000 });

  await row.click();
  const panel = page.getByTestId("document-panel");
  await expect(panel.getByTestId("fix-reason")).toHaveText(
    "Too small — move closer or upload a larger image",
  );
  await expect(panel.getByRole("button", { name: "Replace file" })).toBeVisible();
  await expect(panel.getByRole("button", { name: /process anyway/ })).toHaveCount(0);

  // Another picture that is still too small: the same document runs again and stops again, so
  // this needs no AI call. A sharp photo would go on to triage.
  const replacement = `replacement-${tag()}.png`;
  await panel.getByTestId("fix-file").setInputFiles({
    name: replacement,
    mimeType: "image/png",
    buffer: randomPng(20),
  });
  await expect(panel.getByTestId("document-panel-title")).toHaveText(replacement);
  const replaced = page.getByTestId("batch-document").filter({ hasText: replacement });
  await expect(replaced.getByTestId("status-chip")).toHaveText("Unclear image", {
    timeout: 30_000,
  });
  await expect(page.getByTestId("batch-document").filter({ hasText: name })).toHaveCount(0);
});

test("uploading 10 files shows the batch counts moving live until done", async ({ page }) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
  // Gone if the page loads again: the counts must change by live updates alone.
  await page.evaluate(() => ((window as unknown as Record<string, boolean>).__noReload = true));
  // Every value the "Unclear image" count of this test's batch shows, in order. Other tests upload
  // as the same user meanwhile, so their batches can be listed above it.
  const run = tag();
  await page.evaluate((run) => {
    const seen: string[] = [];
    (window as unknown as Record<string, string[]>).__unclearCounts = seen;
    new MutationObserver(() => {
      const batch = Array.from(document.querySelectorAll('[data-testid="batch"]')).find((b) =>
        b.textContent?.includes(run),
      );
      const chip = batch?.querySelector('[data-testid="batch-count"][data-status="unclear_image"]');
      const text = chip?.textContent ?? "";
      if (text && seen[seen.length - 1] !== text) seen.push(text);
    }).observe(document.body, { subtree: true, childList: true, characterData: true });
  }, run);

  // The first file goes up on its own (its reply gives the batch); the other nine are held until
  // the batch shows its first result, so the count is seen climbing however fast the checks are.
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  let uploads = 0;
  await page.route(
    (url) => url.pathname === "/api/documents",
    async (route) => {
      if (route.request().method() === "POST" && uploads++ > 0) await held;
      await route.continue();
    },
  );

  // Too small to read: each one stops at the quality check, so no AI call is needed.
  const names = Array.from({ length: 10 }, (_, i) => `bulk-${i}-${run}.png`);
  await picker(page).setInputFiles(
    names.map((name) => ({ name, mimeType: "image/png", buffer: randomPng(16) })),
  );

  const batch = page
    .getByTestId("batch")
    .filter({ has: page.getByTestId("batch-document").filter({ hasText: run }) });
  const unclear = batch.getByTestId("batch-count").filter({ hasText: "Unclear image" });
  await expect(unclear).toHaveText("Unclear image 1", { timeout: 30_000 });
  release();
  await expect(unclear).toHaveText("Unclear image 10", { timeout: 60_000 });
  await expect(batch.getByTestId("batch-progress-text")).toHaveText("10 documents");
  await expect(batch.getByRole("progressbar")).toHaveCount(0); // shown only while running
  const group = batch.locator('[data-testid="status-group"][data-status="unclear_image"]');
  await expect(group.getByTestId("batch-document")).toHaveCount(10);
  await expect(group.getByTestId("document-reason").first()).toHaveText(
    "Too small — move closer or upload a larger image",
  );

  const seen = await page.evaluate(
    () => (window as unknown as Record<string, string[]>).__unclearCounts,
  );
  expect(seen.length).toBeGreaterThan(1); // it counted up, not jumped straight to 10
  expect(seen[seen.length - 1]).toBe("Unclear image 10");
  expect(await page.evaluate(() => (window as unknown as Record<string, boolean>).__noReload)).toBe(
    true,
  );

  // Delete the batch: its documents go with it.
  page.once("dialog", (dialog) => {
    expect(dialog.message()).toBe(
      "Delete this upload? This deletes 10 documents. It can't be undone.",
    );
    void dialog.accept();
  });
  await batch.getByRole("button", { name: "Delete upload" }).click();
  await expect(page.getByTestId("batch-document").filter({ hasText: names[0] })).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Uploads" })).toBeVisible();
  await expect(page.locator('[aria-busy="true"]')).toHaveCount(0);
  await expect(page.getByTestId("batch-document").filter({ hasText: names[0] })).toHaveCount(0);
});

test("uploading with 'Bank or card statement' shows it on the document (S-34.21)", async ({
  page,
}) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  const kind = page.getByTestId("upload-kind");
  await expect(kind).toHaveValue("auto");
  await kind.selectOption({ label: "Bank or card statement" });

  // Too small to pass the quality check: it stops before triage, so this needs no AI call.
  const name = `statement-${tag()}.png`;
  await picker(page).setInputFiles({ name, mimeType: "image/png", buffer: randomPng(16) });
  const row = page.getByTestId("batch-document").filter({ hasText: name });
  await expect(row.getByTestId("status-chip")).toHaveText("Unclear image", { timeout: 30_000 });

  await row.click();
  const panel = page.getByTestId("document-panel");
  const bar = panel.getByTestId("kind-bar");
  await expect(bar.getByTestId("kind-bar-kind")).toHaveText("Bank or card statement");

  // "Read again as…" saves the new choice and reads the same file again.
  await bar.getByTestId("read-again-as").click();
  await page.getByRole("menuitem", { name: "Other" }).click();
  await expect(bar.getByTestId("kind-bar-kind")).toHaveText("Other");
  await expect(row.getByTestId("status-chip")).toHaveText("Unclear image", { timeout: 30_000 });

  // The choice is remembered on this device.
  await page.reload();
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
  await expect(page.getByTestId("upload-kind")).toHaveValue("statement");
});

// A long upload (S-35.8): an open batch shows its first 20 documents, then "Show more" shows the
// rest. Each file is too small to read, so it stops at the quality check with no AI call.
test("an open upload shows 20 documents, then the rest on Show more", async ({ page }) => {
  test.slow();
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
  await expect(page.getByRole("heading", { name: "Uploads" })).toBeVisible();

  const run = tag();
  const names = Array.from({ length: 22 }, (_, i) => `long-${i}-${run}.png`);
  await picker(page).setInputFiles(
    names.map((name) => ({ name, mimeType: "image/png", buffer: randomPng(16) })),
  );
  const batch = page
    .getByTestId("batch")
    .filter({ has: page.getByTestId("batch-document").filter({ hasText: run }) });
  await expect(batch.getByTestId("batch-progress-text")).toHaveText("22 documents", {
    timeout: 90_000,
  });

  const documents = batch.getByTestId("batch-document");
  await expect(documents).toHaveCount(20);
  // The group's heading counts all of them.
  await expect(batch.getByTestId("status-group")).toContainText("Unclear image · 22");
  await batch.getByRole("button", { name: "Show more (2 left)" }).click();
  await expect(documents).toHaveCount(22);
  await expect(batch.getByRole("button", { name: /^Show more/ })).toHaveCount(0);
});
