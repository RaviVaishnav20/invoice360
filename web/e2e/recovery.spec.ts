import { randomBytes } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { deflateSync } from "node:zlib";

import { expect, request, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// A web app that recovers from interruptions (S-36.10). Files are made here, or are synthetic
// fixtures; nothing from evals/private/ is needed.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const ADMIN_EMAIL = "e2e-admin@example.com";
const USER_EMAIL = "e2e-user@example.com";
const TEMP_PASSWORD = "temporary-pass-123";
const OWN_PASSWORD = "my-own-password-456";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

const tag = () => randomBytes(4).toString("hex");

async function signIn(page: Page, email: string, password: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

/**
 * A new `e2e-temp-…` user, signed in on `page` at /upload with a password of their own: uploads are limited
 * per user and minute, so a big folder here doesn't slow the other tests' uploads.
 */
async function signInAsNewUser(page: Page, baseURL: string, project: string) {
  const email = `e2e-temp-folder-${project}-${Date.now()}@example.com`;
  const admin = await request.newContext({ baseURL });
  try {
    const login = await admin.post("/api/auth/login", {
      data: { email: ADMIN_EMAIL, password: PASSWORD },
    });
    expect(login.ok()).toBe(true);
    const created = await admin.post("/api/admin/users", {
      data: { email, display_name: "Folder Test", password: TEMP_PASSWORD },
    });
    expect(created.status()).toBe(201);
  } finally {
    await admin.dispose();
  }
  const login = await page.request.post("/api/auth/login", {
    data: { email, password: TEMP_PASSWORD },
  });
  expect(login.ok()).toBe(true);
  const changed = await page.request.post("/api/auth/password", {
    data: { current_password: TEMP_PASSWORD, new_password: OWN_PASSWORD },
  });
  expect(changed.ok()).toBe(true);
  // The page shares these cookies: it is signed in as them now.
  await page.goto("/upload");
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

/** A valid 16×16 RGB PNG with random pixels: too small to read, so no AI call is made. */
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

test("a folder of 80 small files all upload, past the per-minute upload limit", async ({
  page,
  baseURL,
}, info) => {
  // Over the upload limit (60 a minute by default), the rest wait out the server's Retry-After.
  test.setTimeout(240_000);
  await signInAsNewUser(page, baseURL ?? "http://localhost:3000", info.project.name);

  const run = tag();
  const folder = mkdtempSync(path.join(tmpdir(), `folder-${run}-`));
  try {
    for (let i = 0; i < 80; i++) {
      writeFileSync(
        path.join(folder, `photo-${String(i).padStart(2, "0")}-${run}.png`),
        randomPng(),
      );
    }
    let tooMany = 0;
    page.on("response", (response) => {
      if (response.url().endsWith("/api/documents") && response.status() === 429) tooMany++;
    });

    await page.getByLabel("Choose folder").setInputFiles(folder);

    const rows = page.getByTestId("upload-row").filter({ hasText: run });
    await expect(rows).toHaveCount(80);
    await expect(rows.and(page.locator('[data-outcome="stored"]'))).toHaveCount(80, {
      timeout: 200_000,
    });
    await expect(rows.and(page.locator('[data-outcome="error"]'))).toHaveCount(0);
    info.annotations.push({ type: "429 replies retried", description: String(tooMany) });
  } finally {
    rmSync(folder, { recursive: true, force: true });
  }
});

test("a CCITT fax-style scan shows its page", async ({ page }) => {
  await signIn(page, USER_EMAIL, PASSWORD);
  await page.goto("/upload");
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });

  // A synthetic 1-bit page stored with CCITTFaxDecode (Group 4). A comment after %%EOF makes
  // each upload new, so it isn't refused as a duplicate.
  const run = tag();
  const name = `ccitt-${run}.pdf`;
  const fixture = readFileSync(path.join(__dirname, "fixtures", "ccitt-scan.pdf"));
  const buffer = Buffer.concat([fixture, Buffer.from(`%${run}\n`, "latin1")]);
  await page
    .getByLabel("Choose files")
    .setInputFiles({ name, mimeType: "application/pdf", buffer });
  await expect(page.getByTestId("upload-row").filter({ hasText: name })).toHaveAttribute(
    "data-outcome",
    "stored",
  );

  await page.getByTestId("batch-document").filter({ hasText: name }).getByRole("button").click();
  const panel = page.getByTestId("document-panel");
  await expect(panel.getByRole("heading", { name })).toBeVisible();
  const canvas = panel.locator("canvas");
  await expect(canvas).toHaveAttribute("data-rendered-page", "1", { timeout: 30_000 });

  // The scan was decoded, not drawn as a blank page: about a fifth of it is black.
  const dark = await canvas.evaluate((el) => {
    const c = el as HTMLCanvasElement;
    const { data } = c.getContext("2d")!.getImageData(0, 0, c.width, c.height);
    let n = 0;
    for (let i = 0; i < data.length; i += 4) if (data[i] < 128) n++;
    return n / (data.length / 4);
  });
  expect(dark).toBeGreaterThan(0.1);
  expect(dark).toBeLessThan(0.4);
});
