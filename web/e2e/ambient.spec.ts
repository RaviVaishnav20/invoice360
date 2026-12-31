import { expect, test, type Locator, type Page } from "@playwright/test";

import { TABS } from "./tabs";
import { SIGN_IN_TIMEOUT } from "./timeouts";

// Seeded by `python -m app.cli seed-e2e` (run by `make e2e`).
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER = "e2e-user@example.com";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page) {
  await page.goto("/");
  await expect(page).toHaveURL(/\/sign-in/);
  await page.getByLabel("Email").fill(USER);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

async function open(page: Page, path: string) {
  await page.goto(path);
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
  await expect(page.getByRole("main").getByRole("heading", { level: 1 })).toBeVisible();
  await page.waitForLoadState("networkidle");
}

type Glow = {
  position: string;
  pointerEvents: string;
  zIndex: number;
  gradients: number;
  image: string;
  /** Its box against the screen's: left, top, right and bottom edges. */
  box: [number, number, number, number];
  screen: [number, number];
  /** Fills painted between the glow and the content, which would hide it. */
  covered: string[];
  /** Whether a click anywhere on a grid over the screen can land on it. */
  hit: boolean;
  moving: boolean;
};

/** How the glow is drawn on the page being shown. */
async function glow(locator: Locator): Promise<Glow> {
  return locator.evaluate((el) => {
    const style = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    const width = document.documentElement.clientWidth;
    const height = window.innerHeight;
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    const context = canvas.getContext("2d", { willReadFrequently: true })!;
    const alpha = (color: string) => {
      context.clearRect(0, 0, 1, 1);
      context.fillStyle = color;
      context.fillRect(0, 0, 1, 1);
      return context.getImageData(0, 0, 1, 1).data[3];
    };
    // The page's own fill is the canvas's, under the glow. Anything else with a fill, from the
    // root down to the page's content, would be painted over it.
    const covered: string[] = [];
    const between = [
      document.documentElement,
      ...Array.from(document.querySelectorAll("[data-testid=app-shell], main")),
    ];
    for (const node of between) {
      if (alpha(getComputedStyle(node).backgroundColor) > 0) covered.push(node.tagName);
    }
    let hit = false;
    for (let x = 1; x < width; x += Math.max(1, Math.floor(width / 8))) {
      for (let y = 1; y < height; y += Math.max(1, Math.floor(height / 8))) {
        if (document.elementsFromPoint(x, y)[0] === el) hit = true;
      }
    }
    return {
      position: style.position,
      pointerEvents: style.pointerEvents,
      zIndex: Number(style.zIndex),
      gradients: style.backgroundImage.split("radial-gradient(").length - 1,
      image: style.backgroundImage,
      box: [rect.left, rect.top, rect.right, rect.bottom],
      screen: [width, height],
      covered,
      hit,
      moving:
        el.getAnimations().length > 0 ||
        style.animationName !== "none" ||
        style.transitionDuration.split(",").some((time) => parseFloat(time) > 0),
    };
  });
}

function expectBehind(drawn: Glow, name: string) {
  expect(drawn.position, `${name}: fixed to the screen`).toBe("fixed");
  expect(drawn.zIndex, `${name}: under the page`).toBeLessThan(0);
  expect(drawn.pointerEvents, `${name}: takes no pointer events`).toBe("none");
  expect(drawn.hit, `${name}: nothing lands on it`).toBe(false);
  expect(drawn.gradients, `${name}: two or three gradients`).toBeGreaterThanOrEqual(2);
  expect(drawn.gradients, `${name}: two or three gradients`).toBeLessThanOrEqual(3);
  expect(drawn.covered, `${name}: nothing opaque over it`).toEqual([]);
  const [left, top, right, bottom] = drawn.box;
  expect(left, `${name}: from the left edge`).toBeLessThanOrEqual(0);
  expect(top, `${name}: from the top edge`).toBeLessThanOrEqual(0);
  expect(right, `${name}: to the right edge`).toBeGreaterThanOrEqual(drawn.screen[0]);
  expect(bottom, `${name}: to the bottom edge`).toBeGreaterThanOrEqual(drawn.screen[1]);
  expect(drawn.moving, `${name}: still`).toBe(false);
}

// Ambient light (S-35.5). `lib/ambient.test.ts` checks the stylesheet; this measures what the
// browser drew. That text keeps 4.5:1 over the glow is measured in `glass.spec.ts`, whose
// contrast check (`contrast.ts`) counts the glow's colours as part of the page.
test("the glow is behind every tab, fills the screen and takes no pointer events", async ({
  page,
}) => {
  // Ten pages, each waited for until it is quiet.
  test.slow();
  await page.goto("/sign-in");
  await expect(page.getByLabel("Email")).toBeVisible();
  const light = page.getByTestId("ambient-light");
  await expect(light).toHaveCount(1);
  expectBehind(await glow(light), "/sign-in");
  await signIn(page);
  for (const [path] of TABS) {
    await open(page, path);
    await expect(light, path).toHaveCount(1);
    expectBehind(await glow(light), path);
  }
});

test("the glow stays put while the page scrolls", async ({ page }) => {
  await signIn(page);
  await open(page, "/settings");
  const light = page.getByTestId("ambient-light");
  const before = (await glow(light)).box;
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
  expect((await glow(light)).box).toEqual(before);
});

test("the glow has a dark version", async ({ page }) => {
  await signIn(page);
  await open(page, "/overview");
  const light = page.getByTestId("ambient-light");
  const inLight = await glow(light);
  await page.locator("html").evaluate((el) => el.classList.add("dark"));
  const inDark = await glow(light);
  expectBehind(inDark, "dark");
  expect(inDark.image).not.toBe(inLight.image);
});

test("nothing of it moves, with or without reduce motion", async ({ page }) => {
  await signIn(page);
  for (const reducedMotion of ["no-preference", "reduce"] as const) {
    await page.emulateMedia({ reducedMotion });
    await open(page, "/overview");
    expect((await glow(page.getByTestId("ambient-light"))).moving, reducedMotion).toBe(false);
  }
});

test("a card picks the light up: a top highlight and a shadow in its colour", async ({ page }) => {
  await signIn(page);
  await open(page, "/overview");
  const card = page.getByRole("main").locator(".surface-card").first();
  await expect(card).toBeVisible();
  for (const theme of ["light", "dark"] as const) {
    if (theme === "dark") await page.locator("html").evaluate((el) => el.classList.add("dark"));
    const shadows = await card.evaluate((el) => {
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 1;
      const context = canvas.getContext("2d", { willReadFrequently: true })!;
      // One entry for each shadow: commas inside a colour don't split.
      const parts = getComputedStyle(el).boxShadow.split(/,(?![^(]*\))/);
      return parts.map((part) => {
        const color = /^\s*([a-z-]+\([^)]*\)|#[0-9a-f]+)/i.exec(part)?.[1] ?? "";
        // Opaque, so a faint shadow's hue isn't rounded away.
        context.clearRect(0, 0, 1, 1);
        context.fillStyle = color.replace(/\s*\/\s*[\d.]+%?\s*\)/, ")");
        context.fillRect(0, 0, 1, 1);
        const [r, g, b] = context.getImageData(0, 0, 1, 1).data;
        const offsets = part.replace(color, "").match(/-?[\d.]+px/g) ?? [];
        return {
          inset: /\binset\b/.test(part),
          y: parseFloat(offsets[1] ?? "0"),
          tinted: Math.max(r, g, b) - Math.min(r, g, b) > 4,
        };
      });
    });
    const highlight = shadows.filter((shadow) => shadow.inset);
    expect(highlight, `${theme}: a top highlight`).toHaveLength(1);
    expect(highlight[0].y, `${theme}: along the top edge`).toBeGreaterThan(0);
    const cast = shadows.filter((shadow) => !shadow.inset);
    expect(cast.length, `${theme}: a shadow`).toBeGreaterThan(0);
    for (const shadow of cast) expect(shadow.tinted, `${theme}: tinted shadow`).toBe(true);
  }
});
