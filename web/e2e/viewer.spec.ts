import { randomBytes } from "node:crypto";
import { deflateSync } from "node:zlib";

import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// The document viewer (S-3.3). Files are made here, with random content, so every run uploads new
// files and nothing from evals/private/ is needed.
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

/** A valid 16×16 RGB PNG with random pixels. */
function randomPng(): Buffer {
  const size = 16;
  const header = Buffer.alloc(13);
  header.writeUInt32BE(size, 0);
  header.writeUInt32BE(size, 4);
  header.set([8, 2, 0, 0, 0], 8);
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

/** A valid PDF with `pages` A4 pages, each saying "Page n" plus a random tag. */
function pdf(pages: number): Buffer {
  const tag = randomBytes(4).toString("hex");
  const objects: string[] = [];
  const kids = Array.from({ length: pages }, (_, i) => `${3 + i * 2} 0 R`).join(" ");
  const font = 3 + pages * 2;
  objects.push("<< /Type /Catalog /Pages 2 0 R >>");
  objects.push(`<< /Type /Pages /Kids [${kids}] /Count ${pages} >>`);
  for (let i = 0; i < pages; i++) {
    const text = `BT /F1 36 Tf 72 720 Td (Page ${i + 1} ${tag}) Tj ET`;
    objects.push(
      `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents ${4 + i * 2} 0 R ` +
        `/Resources << /Font << /F1 ${font} 0 R >> >> >>`,
    );
    objects.push(`<< /Length ${text.length} >>\nstream\n${text}\nendstream`);
  }
  objects.push("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>");

  let out = "%PDF-1.4\n";
  const offsets: number[] = [];
  objects.forEach((body, i) => {
    offsets.push(Buffer.byteLength(out));
    out += `${i + 1} 0 obj\n${body}\nendobj\n`;
  });
  const xref = Buffer.byteLength(out);
  out += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const offset of offsets) out += `${String(offset).padStart(10, "0")} 00000 n \n`;
  out += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out, "latin1");
}

const tag = () => randomBytes(4).toString("hex");

async function upload(page: Page, files: { name: string; mimeType: string; buffer: Buffer }[]) {
  await page.getByLabel("Choose files").setInputFiles(files);
  for (const { name } of files) {
    await expect(page.getByTestId("upload-row").filter({ hasText: name })).toHaveAttribute(
      "data-outcome",
      "stored",
    );
  }
}

async function open(page: Page, name: string) {
  await page.getByTestId("batch-document").filter({ hasText: name }).getByRole("button").click();
  const panel = page.getByTestId("document-panel");
  await expect(panel).toBeVisible();
  await expect(panel.getByRole("heading", { name })).toBeVisible();
  return panel;
}

test.beforeEach(async ({ page }) => {
  await signIn(page);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
});

test("a 3-page PDF opens in the side panel and moves between pages", async ({ page }) => {
  const name = `statement-${tag()}.pdf`;
  await upload(page, [{ name, mimeType: "application/pdf", buffer: pdf(3) }]);

  const fileRequest = page.waitForRequest(/\/api\/documents\/[^/]+\/file(\?v=\w+)?$/);
  const panel = await open(page, name);
  await fileRequest;

  const indicator = panel.getByTestId("page-indicator");
  const canvas = panel.locator("canvas");
  await expect(indicator).toHaveText("Page 1 of 3");
  await expect(canvas).toHaveAttribute("data-rendered-page", "1");
  await expect(panel.getByRole("button", { name: "Previous page" })).toBeDisabled();

  await panel.getByRole("button", { name: "Next page" }).click();
  await expect(indicator).toHaveText("Page 2 of 3");
  await expect(canvas).toHaveAttribute("data-rendered-page", "2");

  await panel.getByRole("button", { name: "Next page" }).click();
  await expect(indicator).toHaveText("Page 3 of 3");
  await expect(canvas).toHaveAttribute("data-rendered-page", "3");
  await expect(panel.getByRole("button", { name: "Next page" })).toBeDisabled();

  await panel.getByRole("button", { name: "Previous page" }).click();
  await expect(indicator).toHaveText("Page 2 of 3");
  await expect(canvas).toHaveAttribute("data-rendered-page", "2");

  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();
});

test("going back to a page with a PDF open draws it again", async ({ page }) => {
  // With cacheComponents, a page left behind is kept hidden: its effects are cleaned up (the PDF
  // is destroyed) but its state isn't. Coming back must not use the destroyed PDF.
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const name = `back-${tag()}.pdf`;
  await upload(page, [{ name, mimeType: "application/pdf", buffer: pdf(2) }]);
  const panel = await open(page, name);
  await expect(panel.locator("canvas")).toHaveAttribute("data-rendered-page", "1");

  // A client-side navigation (the open panel covers the nav links).
  await page.evaluate(() =>
    (window as unknown as { next: { router: { push: (href: string) => void } } }).next.router.push(
      "/invoices",
    ),
  );
  await expect(page).toHaveURL(/\/invoices/);
  await page.goBack();
  await expect(page).toHaveURL(/\/upload/);

  await expect(page.getByTestId("document-panel").locator("canvas")).toHaveAttribute(
    "data-rendered-page",
    "1",
  );
  expect(errors).toEqual([]);
});

test("an image can be zoomed and rotated", async ({ page }) => {
  const name = `receipt-${tag()}.png`;
  await upload(page, [{ name, mimeType: "image/png", buffer: randomPng() }]);
  const panel = await open(page, name);

  const image = panel.getByRole("img", { name: "Page 1" });
  await expect(image).toHaveJSProperty("complete", true);
  // The page image (the processed page once preprocessed), not the original file.
  await expect(image).toHaveAttribute("src", /\/api\/documents\/[^/]+\/pages\/1(\?v=\w+)?$/);
  await expect(panel.getByTestId("page-indicator")).toHaveText("Page 1 of 1");

  const stage = panel.getByTestId("viewer-page");
  await panel.getByRole("button", { name: "Zoom in" }).click();
  await panel.getByRole("button", { name: "Rotate" }).click();
  await expect(stage).toHaveAttribute("style", /scale\(1\.25\) rotate\(90deg\)/);

  await panel.getByRole("button", { name: "Reset view" }).click();
  await expect(stage).toHaveAttribute("style", /scale\(1\) rotate\(0deg\)/);
});

test("a combined document shows each photo as a page", async ({ page }) => {
  await page.getByLabel("These are one invoice").check();
  const first = `page-a-${tag()}.png`;
  const second = `page-b-${tag()}.png`;
  await page.getByLabel("Choose files").setInputFiles([
    { name: first, mimeType: "image/png", buffer: randomPng() },
    { name: second, mimeType: "image/png", buffer: randomPng() },
  ]);
  const entry = page.getByTestId("batch-document").filter({ hasText: first });
  await expect(entry).toContainText("2 pages");

  await entry.getByRole("button").click();
  const panel = page.getByTestId("document-panel");
  await expect(panel.getByTestId("page-indicator")).toHaveText("Page 1 of 2");
  await expect(panel.getByRole("img", { name: "Page 1" })).toHaveAttribute(
    "src",
    /\/api\/documents\/[^/]+\/pages\/1(\?v=\w+)?$/,
  );
  await panel.getByRole("button", { name: "Next page" }).click();
  await expect(panel.getByRole("img", { name: "Page 2" })).toHaveAttribute(
    "src",
    /\/pages\/2(\?v=\w+)?$/,
  );
});
