import { expect, test, type Page } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// The installable app and the Scan screen (S-16.2), and several pages per invoice from the camera
// (S-16.3). Images are drawn in the browser with random noise, so every run uploads new files and
// nothing from evals/private/ is needed.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page, path = "/scan") {
  await page.goto(path);
  await expect(page).toHaveURL(/\/sign-in/);
  await page.getByLabel("Email").fill(USER_EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

/**
 * A 4000×3000 JPEG of about 4 MB that looks enough like a photographed receipt. `blurred` gives a
 * shaky photo that fails the quality check.
 */
async function phonePhoto(page: Page, blurred = false): Promise<Buffer> {
  const base64 = await page.evaluate(async (blurred) => {
    const canvas = document.createElement("canvas");
    canvas.width = 4000;
    canvas.height = 3000;
    const ctx = canvas.getContext("2d")!;
    const fill = ctx.createLinearGradient(0, 0, 4000, 3000);
    fill.addColorStop(0, "#d8cfc0");
    fill.addColorStop(1, "#8a7f70");
    ctx.fillStyle = fill;
    ctx.fillRect(0, 0, 4000, 3000);
    ctx.fillStyle = "#222";
    ctx.font = "60px sans-serif";
    for (let i = 0; i < 40; i++) {
      ctx.fillText(`ITEM ${i}   AED ${(i * 3.75).toFixed(2)}`, 1200, 200 + i * 65);
    }
    const image = ctx.getImageData(0, 0, 4000, 3000);
    const px = image.data;
    for (let i = 0; i < px.length; i += 4) {
      const n = (Math.random() - 0.5) * 32;
      px[i] += n;
      px[i + 1] += n;
      px[i + 2] += n;
    }
    ctx.putImageData(image, 0, 0);
    let out = canvas;
    if (blurred) {
      out = document.createElement("canvas");
      out.width = 4000;
      out.height = 3000;
      const soft = out.getContext("2d")!;
      soft.filter = "blur(40px)";
      soft.drawImage(canvas, 0, 0);
    }
    const blob = await new Promise<Blob>((done) => out.toBlob((b) => done(b!), "image/jpeg", 0.9));
    const bytes = new Uint8Array(await blob.arrayBuffer());
    let binary = "";
    for (let i = 0; i < bytes.length; i += 0x8000) {
      binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    }
    return btoa(binary);
  }, blurred);
  return Buffer.from(base64, "base64");
}

/** A small noisy PNG, like a screenshot. */
async function screenshotPng(page: Page): Promise<Buffer> {
  const base64 = await page.evaluate(async () => {
    const canvas = document.createElement("canvas");
    canvas.width = 640;
    canvas.height = 1200;
    const ctx = canvas.getContext("2d")!;
    const image = ctx.createImageData(640, 1200);
    for (let i = 0; i < image.data.length; i++) image.data[i] = Math.random() * 255;
    ctx.putImageData(image, 0, 0);
    const url = canvas.toDataURL("image/png");
    return url.slice(url.indexOf(",") + 1);
  });
  return Buffer.from(base64, "base64");
}

/**
 * Waits for the next upload, then fetches the file the API stored for it: its size and type
 * show what the browser actually sent.
 */
async function storedFile(page: Page): Promise<{ size: number; type: string }> {
  const res = await page.waitForResponse(
    (r) => r.request().method() === "POST" && new URL(r.url()).pathname === "/api/documents",
  );
  const body = (await res.json()) as { results: { document_id: string | null }[] };
  const id = body.results[0]?.document_id;
  expect(id, "the upload stored a document").toBeTruthy();
  const file = await page.request.get(`/api/documents/${id}/file`);
  expect(file.ok()).toBe(true);
  return { size: (await file.body()).length, type: file.headers()["content-type"].split(";")[0] };
}

test("the manifest makes the app installable and opens it on Scan", async ({ request }) => {
  const res = await request.get("/manifest.webmanifest");
  expect(res.ok()).toBe(true);
  const manifest = await res.json();
  expect(manifest).toMatchObject({ start_url: "/scan", display: "standalone" });
  const sizes = manifest.icons.map((i: { sizes: string }) => i.sizes);
  expect(sizes).toEqual(expect.arrayContaining(["192x192", "512x512"]));
  expect(manifest.icons.some((i: { purpose?: string }) => i.purpose === "maskable")).toBe(true);
  for (const icon of manifest.icons) {
    expect((await request.get(icon.src)).ok(), icon.src).toBe(true);
  }
  expect((await request.get("/icons/apple-touch-icon.png")).ok()).toBe(true);
});

test("the service worker caches the app shell only, never pages or data", async ({ page }) => {
  await signIn(page);
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => undefined));
  // Once it controls the page, visit pages that load invoice data.
  await page.reload();
  await expect.poll(() => page.evaluate(() => !!navigator.serviceWorker.controller)).toBe(true);
  for (const path of ["/invoices", "/overview", "/scan"]) {
    await page.goto(path);
    await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  }
  const cached = await page.evaluate(async () => {
    const urls: string[] = [];
    for (const key of await caches.keys()) {
      const cache = await caches.open(key);
      for (const req of await cache.keys()) urls.push(new URL(req.url).pathname);
    }
    return urls;
  });
  expect(cached).toContain("/offline.html");
  for (const path of cached) {
    expect(path).toMatch(/^\/(_next\/static\/|icons\/|offline\.html$|manifest\.webmanifest$)/);
  }
});

test("Scan opens the rear camera and shrinks a 4 MB photo before upload", async ({ page }) => {
  await signIn(page);
  await expect(page.getByRole("heading", { name: "Scan", exact: true })).toBeVisible();
  const camera = page.getByTestId("scan-input");
  await expect(camera).toHaveAttribute("capture", "environment");
  await expect(camera).toHaveAttribute("accept", "image/*");
  await expect(page.locator("button", { hasText: "Choose files" })).toBeEnabled();

  const photo = await phonePhoto(page);
  expect(photo.length).toBeGreaterThan(3.5 * 1024 * 1024);

  const name = `scan-${Date.now()}.jpg`;
  await camera.setInputFiles({ name, mimeType: "image/jpeg", buffer: photo });
  // The shot waits in the strip until Done.
  const tray = page.getByTestId("capture-tray");
  await expect(tray.getByTestId("capture-page")).toHaveCount(1);
  await expect(tray).toContainText("Long receipt? Shoot top to bottom with a little overlap.");
  const uploaded = storedFile(page);
  await tray.getByRole("button", { name: "Done" }).click();
  const stored = await uploaded;
  expect(stored.type).toBe("image/jpeg");
  expect(stored.size).toBeGreaterThan(150 * 1024);
  expect(stored.size).toBeLessThan(700 * 1024);

  const row = page.getByTestId("upload-row").filter({ hasText: name });
  await expect(row).toHaveAttribute("data-outcome", "stored", { timeout: 30_000 });
  await expect(row).toContainText("MB →");
  await expect(page.getByTestId("recent-scans")).toContainText(name);
});

test("Choose files sends a screenshot as it is", async ({ page }) => {
  await signIn(page);
  const png = await screenshotPng(page);
  const name = `screenshot-${Date.now()}.png`;
  const uploaded = storedFile(page);
  await page.getByTestId("choose-input").setInputFiles({
    name,
    mimeType: "image/png",
    buffer: png,
  });
  const stored = await uploaded;
  expect(stored).toEqual({ size: png.length, type: "image/png" });
  const row = page.getByTestId("upload-row").filter({ hasText: name });
  await expect(row).toHaveAttribute("data-outcome", "stored", { timeout: 30_000 });
  await expect(row).not.toContainText("→");
});

test("phones get Scan in the bottom bar; laptops keep Upload", async ({ page }, info) => {
  await signIn(page, "/overview");
  const nav = page.getByRole("navigation", { name: "Main" });
  if (info.project.name === "phone") {
    await expect(nav.getByRole("link", { name: "Scan" })).toBeVisible();
    await nav.getByRole("link", { name: "Scan" }).click();
    await expect(page).toHaveURL(/\/scan$/);
  } else {
    await expect(nav.getByRole("link", { name: "Upload" })).toBeVisible();
    await expect(nav.getByRole("link", { name: "Scan" })).toHaveCount(0);
  }
});

// --- Several pages per invoice (S-16.3) ---

type UploadReply = { results: { document_id: string | null; status: string }[] };

/** Take a shot with the camera input and wait for it to join the strip. */
async function shoot(page: Page, name: string, buffer: Buffer, count: number) {
  await page.getByTestId("scan-input").setInputFiles({ name, mimeType: "image/jpeg", buffer });
  await expect(page.getByTestId("capture-page")).toHaveCount(count, { timeout: 30_000 });
}

/** Press Done and return the one document the upload made. */
async function done(page: Page): Promise<string> {
  const reply = page.waitForResponse(
    (r) => r.request().method() === "POST" && new URL(r.url()).pathname === "/api/documents",
  );
  await page.getByTestId("capture-tray").getByRole("button", { name: "Done" }).click();
  const res = await reply;
  const body = (await res.json()) as UploadReply;
  // A combined upload answers for each file, all with the same document.
  expect(body.results.every((r) => r.status === "stored")).toBe(true);
  const ids = new Set(body.results.map((r) => r.document_id));
  expect(ids.size).toBe(1);
  await expect(page.getByTestId("capture-tray")).toHaveCount(0);
  return body.results[0].document_id!;
}

type Detail = { status: string; pages: unknown[]; failed_pages?: number[] };

const detail = async (page: Page, id: string): Promise<Detail> =>
  (await (await page.request.get(`/api/documents/${id}`)).json()) as Detail;

test("three shots, reordered and one retaken, go up as one document of three pages", async ({
  page,
}) => {
  await signIn(page);
  const run = Date.now();
  await shoot(page, `top-${run}.jpg`, await phonePhoto(page), 1);
  const tray = page.getByTestId("capture-tray");
  await expect(tray.getByRole("button", { name: "Add page" })).toBeVisible();
  await shoot(page, `middle-${run}.jpg`, await phonePhoto(page), 2);
  await shoot(page, `bottom-${run}.jpg`, await phonePhoto(page), 3);
  await shoot(page, `extra-${run}.jpg`, await phonePhoto(page), 4);

  // Delete the extra one, then retake page 2.
  await tray.getByRole("button", { name: "Delete page 4" }).click();
  await expect(tray.getByTestId("capture-page")).toHaveCount(3);
  await tray.getByRole("button", { name: "Page 2", exact: true }).click();
  await expect(tray.getByRole("button", { name: "Retake page 2" })).toBeVisible();
  const before = await tray.locator("img").nth(1).getAttribute("src");
  const again = await phonePhoto(page);
  const chooser = page.waitForEvent("filechooser");
  await tray.getByRole("button", { name: "Retake page 2" }).click();
  await (
    await chooser
  ).setFiles({
    name: `middle-again-${run}.jpg`,
    mimeType: "image/jpeg",
    buffer: again,
  });
  await expect(tray.locator("img").nth(1)).not.toHaveAttribute("src", before!);
  await expect(tray.getByTestId("capture-page")).toHaveCount(3);

  // Move page 3 to the front with the keyboard (the same sorting a drag does).
  const third = await tray.locator("img").nth(2).getAttribute("src");
  await tray.getByRole("button", { name: "Page 3", exact: true }).focus();
  // dnd-kit measures the strip between keys, so give it a moment after each.
  for (const key of ["Space", "ArrowLeft", "ArrowLeft", "Space"]) {
    await page.keyboard.press(key);
    await page.waitForTimeout(200);
  }
  await expect(tray.locator("img").first()).toHaveAttribute("src", third!);

  const id = await done(page);
  await expect.poll(async () => (await detail(page, id)).pages.length, { timeout: 60_000 }).toBe(3);
  const row = page.getByTestId("upload-row").filter({ hasText: "3 pages" });
  await expect(row).toHaveAttribute("data-outcome", "stored");
});

test("photos chosen as one invoice join the strip with a scan and go up as one document", async ({
  page,
}) => {
  await signIn(page);
  const run = Date.now();
  await page.getByLabel("These are one invoice").check();
  await page.getByTestId("choose-input").setInputFiles([
    { name: `gallery-1-${run}.jpg`, mimeType: "image/jpeg", buffer: await phonePhoto(page) },
    { name: `gallery-2-${run}.png`, mimeType: "image/png", buffer: await screenshotPng(page) },
  ]);
  await expect(page.getByTestId("capture-page")).toHaveCount(2, { timeout: 30_000 });
  // Nothing went up yet.
  await expect(page.getByTestId("upload-row")).toHaveCount(0);
  await shoot(page, `camera-${run}.jpg`, await phonePhoto(page), 3);

  const id = await done(page);
  await expect.poll(async () => (await detail(page, id)).pages.length, { timeout: 60_000 }).toBe(3);
});

test("a blurry page's notification opens Retake page N, and retaking it runs the document again", async ({
  page,
}) => {
  test.setTimeout(120_000);
  await signIn(page);
  const run = Date.now();
  await shoot(page, `long-1-${run}.jpg`, await phonePhoto(page), 1);
  await shoot(page, `long-2-${run}.jpg`, await phonePhoto(page, true), 2);
  await shoot(page, `long-3-${run}.jpg`, await phonePhoto(page), 3);
  const id = await done(page);

  await expect
    .poll(async () => (await detail(page, id)).status, { timeout: 60_000 })
    .toBe("unclear_image");
  expect((await detail(page, id)).failed_pages).toEqual([2]);

  // Its notification says "Retake page 2" and links to the Scan screen at that page. (Found by its
  // link: the desktop and phone runs each make one for the same user.)
  const link = `/scan?document=${id}&retake=2`;
  type Feed = { items: { id: string; title: string; link: string | null }[] };
  const mine = async () =>
    ((await (await page.request.get("/api/notifications")).json()) as Feed).items.find(
      (n) => n.link === link,
    );
  await expect.poll(async () => (await mine())?.title, { timeout: 30_000 }).toBe("Retake page 2");
  await page.reload();
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
  await page
    .getByRole("button", { name: /^Notifications/ })
    .first()
    .click();
  await expect(
    page.getByTestId("notification-item").filter({ hasText: "Retake page 2" }).first(),
  ).toBeVisible();
  await page.keyboard.press("Escape");
  await page.request.post(`/api/notifications/${(await mine())!.id}/read`);
  await page.goto(link);

  const panel = page.getByTestId("document-panel");
  const retake = panel.getByRole("button", { name: "Retake page 2" });
  await expect(retake).toBeVisible();
  await expect(retake).toHaveAttribute("data-linked", "true");
  await expect(retake).toBeFocused();

  // Retake it: the document leaves unclear_image and runs again.
  await retake.click();
  await panel.getByTestId("fix-file").setInputFiles({
    name: `long-2-again-${run}.jpg`,
    mimeType: "image/jpeg",
    buffer: await phonePhoto(page),
  });
  await expect
    .poll(async () => (await detail(page, id)).status, { timeout: 60_000 })
    .not.toBe("unclear_image");
  expect((await detail(page, id)).pages).toHaveLength(3);
});
