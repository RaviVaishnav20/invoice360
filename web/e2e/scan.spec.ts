import { expect, test, type Page } from "@playwright/test";

// The installable app and the Scan screen (S-16.2). Images are drawn in the browser with random
// noise, so every run uploads new files and nothing from evals/private/ is needed.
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
  await expect(page.getByTestId("app-shell")).toBeVisible();
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

/** A 4000×3000 JPEG of about 4 MB that looks enough like a photographed receipt. */
async function phonePhoto(page: Page): Promise<Buffer> {
  const base64 = await page.evaluate(async () => {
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
    const blob = await new Promise<Blob>((done) =>
      canvas.toBlob((b) => done(b!), "image/jpeg", 0.9),
    );
    const bytes = new Uint8Array(await blob.arrayBuffer());
    let binary = "";
    for (let i = 0; i < bytes.length; i += 0x8000) {
      binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    }
    return btoa(binary);
  });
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
    await expect(page.getByTestId("app-shell")).toBeVisible();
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
  const uploaded = storedFile(page);
  await camera.setInputFiles({ name, mimeType: "image/jpeg", buffer: photo });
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
