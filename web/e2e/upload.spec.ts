import { randomBytes } from "node:crypto";
import { deflateSync } from "node:zlib";

import { expect, test, type Page } from "@playwright/test";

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
  await expect(page.getByTestId("app-shell")).toBeVisible();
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

const tag = () => randomBytes(4).toString("hex");
const picker = (page: Page) => page.locator("input[type=file]");

test("uploading 2 images lists both in recent documents", async ({ page }) => {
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

  const recent = page.getByTestId("recent-document");
  for (const name of names) {
    const entry = recent.filter({ hasText: name });
    await expect(entry).toBeVisible();
    await expect(entry.locator("img")).toHaveJSProperty("complete", true);
  }

  // Still there after a reload: they were stored, not just shown.
  await page.reload();
  for (const name of names) await expect(recent.filter({ hasText: name })).toBeVisible();
});

test("the status chip moves through the stages to Processed without a reload", async ({ page }) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
  // Gone if the page loads again: the chip must change by live updates alone.
  await page.evaluate(() => ((window as unknown as Record<string, boolean>).__noReload = true));

  const name = `live-${tag()}.png`;
  // Large enough to pass the quality check (S-6.1).
  await picker(page).setInputFiles({ name, mimeType: "image/png", buffer: randomPng(640) });
  const chip = page
    .getByTestId("recent-document")
    .filter({ hasText: name })
    .getByTestId("status-chip");

  // Each stub stage takes about a second, so at least one stage label is seen on the way.
  await expect(chip).toHaveText(/Preparing|Checking quality|Classifying|Reading|Checking totals/, {
    timeout: 10_000,
  });
  await expect(chip).toHaveText("Processed", { timeout: 60_000 });
  expect(await page.evaluate(() => (window as unknown as Record<string, boolean>).__noReload)).toBe(
    true,
  );
});

test("the same image again shows 'Already uploaded'", async ({ page }) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  const image = randomPng();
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
  await expect(page.getByTestId("recent-document").filter({ hasText: name })).toHaveCount(0);
});

test("a picture too small to read stops with a reason the user can act on", async ({ page }) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  const name = `tiny-${tag()}.png`;
  await picker(page).setInputFiles({ name, mimeType: "image/png", buffer: randomPng(16) });
  const row = page.getByTestId("recent-document").filter({ hasText: name });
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
  const row = page.getByTestId("recent-document").filter({ hasText: name });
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
  const replaced = page.getByTestId("recent-document").filter({ hasText: replacement });
  await expect(replaced.getByTestId("status-chip")).toHaveText("Unclear image", {
    timeout: 30_000,
  });
  await expect(page.getByTestId("recent-document").filter({ hasText: name })).toHaveCount(0);
});
