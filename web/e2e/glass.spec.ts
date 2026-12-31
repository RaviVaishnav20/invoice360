import { expect, test, type Locator, type Page } from "@playwright/test";

import { TABS } from "./tabs";
import { SIGN_IN_TIMEOUT } from "./timeouts";

// Seeded by `python -m app.cli seed-e2e` (run by `make e2e`).
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER = "e2e-user@example.com";

/** WCAG AA for body text. */
const MIN_CONTRAST = 4.5;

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

type Surface = { blur: number; alpha: number; shadow: boolean; border: boolean };

/** How a surface is drawn: its backdrop blur in pixels, how opaque its fill is, its edge. */
async function surface(locator: Locator): Promise<Surface> {
  return locator.evaluate((el) => {
    const style = getComputedStyle(el);
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    const context = canvas.getContext("2d", { willReadFrequently: true })!;
    context.fillStyle = style.backgroundColor;
    context.fillRect(0, 0, 1, 1);
    const blur = /blur\(([\d.]+)px\)/.exec(style.backdropFilter);
    const widths = ["Top", "Right", "Bottom", "Left"].map((side) =>
      parseFloat(style.getPropertyValue(`border-${side.toLowerCase()}-width`)),
    );
    return {
      blur: blur ? Number(blur[1]) : 0,
      alpha: context.getImageData(0, 0, 1, 1).data[3] / 255,
      shadow: style.boxShadow !== "none",
      border: widths.some((width) => width > 0 && width <= 1),
    };
  });
}

/** Translucent, blurred, with a hairline border and a shadow. */
async function expectGlass(locator: Locator, name: string) {
  await expect(locator, name).toBeVisible();
  const drawn = await surface(locator);
  expect(drawn.blur, `${name}: backdrop blur`).toBeGreaterThan(0);
  expect(drawn.alpha, `${name}: see-through fill`).toBeLessThan(1);
  expect(drawn.alpha, `${name}: a fill all the same`).toBeGreaterThan(0.5);
  expect(drawn.shadow, `${name}: shadow`).toBe(true);
  expect(drawn.border, `${name}: hairline border`).toBe(true);
}

/** Opaque and without blur: the plain fallback. */
async function expectPlain(locator: Locator, name: string) {
  await expect(locator, name).toBeVisible();
  const drawn = await surface(locator);
  expect(drawn.blur, `${name}: no blur`).toBe(0);
  expect(drawn.alpha, `${name}: opaque fill`).toBe(1);
}

type Low = { text: string; ratio: number; color: string; on: string };

/**
 * The text inside `scope` whose contrast with what is painted behind it is under `min`. What is
 * behind is each ancestor's fill laid over the next, down to the page, so a see-through surface
 * counts as it is drawn over the page's own colour.
 */
async function lowContrast(scope: Locator, min: number): Promise<Low[]> {
  return scope.evaluateAll((roots, min) => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    const context = canvas.getContext("2d", { willReadFrequently: true })!;
    type Rgba = [number, number, number, number];
    const rgba = (color: string): Rgba => {
      context.clearRect(0, 0, 1, 1);
      context.fillStyle = color;
      context.fillRect(0, 0, 1, 1);
      const [r, g, b, a] = context.getImageData(0, 0, 1, 1).data;
      return [r, g, b, a / 255];
    };
    const over = (top: Rgba, under: Rgba): Rgba => [
      top[0] * top[3] + under[0] * (1 - top[3]),
      top[1] * top[3] + under[1] * (1 - top[3]),
      top[2] * top[3] + under[2] * (1 - top[3]),
      1,
    ];
    const luminance = ([r, g, b]: Rgba) => {
      const linear = (c: number) => {
        const s = c / 255;
        return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
      };
      return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
    };
    const behind = (el: Element): Rgba => {
      const fills: Rgba[] = [];
      for (let node: Element | null = el; node; node = node.parentElement) {
        const fill = rgba(getComputedStyle(node).backgroundColor);
        if (fill[3] > 0) fills.push(fill);
        if (fill[3] === 1) break;
      }
      return fills.reduceRight((under, top) => over(top, under), [255, 255, 255, 1] as Rgba);
    };
    const faded = (el: Element) => {
      for (let node: Element | null = el; node; node = node.parentElement) {
        if (Number(getComputedStyle(node).opacity) < 1) return true;
      }
      return false;
    };

    const found: Low[] = [];
    const seen = new Set<Element>();
    for (const root of roots) {
      for (const el of [root, ...Array.from(root.querySelectorAll("*"))]) {
        if (seen.has(el)) continue;
        seen.add(el);
        const text = Array.from(el.childNodes)
          .filter((node) => node.nodeType === Node.TEXT_NODE)
          .map((node) => node.textContent?.trim() ?? "")
          .join(" ")
          .trim();
        if (!text || !el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) {
          continue;
        }
        // Read by screen readers only, or switched off (drawn faded on purpose).
        if (el.closest(".sr-only") || el.closest(":disabled, [aria-disabled=true]")) continue;
        if (faded(el)) continue;
        const style = getComputedStyle(el);
        const background = behind(el);
        const ink = over(rgba(el instanceof SVGElement ? style.fill : style.color), background);
        const [light, dark] = [luminance(ink), luminance(background)].sort((a, b) => b - a);
        const ratio = (light + 0.05) / (dark + 0.05);
        if (ratio < min) {
          found.push({
            text: text.slice(0, 40),
            ratio: Math.round(ratio * 100) / 100,
            color: style.color,
            on: `rgb(${background.slice(0, 3).map(Math.round).join(" ")})`,
          });
        }
      }
    }
    return found;
  }, min);
}

const MENU = '[data-slot="dropdown-menu-content"]';
const CARDS = ".surface-card";

async function openMenu(page: Page, phone: boolean): Promise<Locator> {
  if (phone) {
    await page
      .getByRole("navigation", { name: "Main" })
      .getByRole("button", { name: "More" })
      .click();
  } else {
    await page.getByRole("button", { name: "User menu" }).click();
  }
  const menu = page.locator(MENU);
  await expect(menu).toBeVisible();
  // The menu fades and grows in; measure it once it is still.
  await expect
    .poll(() => menu.evaluate((el) => el.getAnimations().every((a) => a.playState === "finished")))
    .toBe(true);
  return menu;
}

/** Nothing in the app switches to dark yet; its values are checked here all the same. */
async function goDark(page: Page) {
  await page.locator("html").evaluate((el) => el.classList.add("dark"));
  // Buttons fade from one colour to the next; measure once they have arrived.
  await expect
    .poll(() =>
      page.evaluate(() => document.getAnimations().every((a) => a.playState === "finished")),
    )
    .toBe(true);
}

// Layered glass (S-35.4). `lib/surfaces.test.ts` checks the classes; this measures what the
// browser drew.
test("what floats over the page is see-through with a backdrop blur", async ({
  page,
}, testInfo) => {
  const phone = testInfo.project.name === "phone";
  await signIn(page);
  await open(page, "/overview");
  if (phone) {
    await expectGlass(page.getByTestId("app-shell").locator("header"), "phone header");
    await expectGlass(page.locator("nav[aria-label=Main]:visible"), "bottom bar");
  } else {
    await expectGlass(page.locator("aside"), "sidebar");
  }
  await expectGlass(await openMenu(page, phone), "menu");
});

test("a card sits on the page as a lighter glass than what floats", async ({ page }, testInfo) => {
  const phone = testInfo.project.name === "phone";
  await signIn(page);
  await open(page, "/overview");
  const card = page.getByRole("main").locator(CARDS).first();
  await expectGlass(card, "card");
  const onCard = await surface(card);
  const floating = await surface(await openMenu(page, phone));
  expect(onCard.blur, "a card blurs less").toBeLessThan(floating.blur);
  expect(onCard.alpha, "a card is less see-through").toBeGreaterThan(floating.alpha);
  // The page itself is opaque, and not the colour of a card.
  await expectPlain(page.locator("body"), "page");
});

for (const theme of ["light", "dark"] as const) {
  test(`text on the page, on a card and in a menu keeps 4.5:1 (${theme})`, async ({
    page,
  }, testInfo) => {
    // Ten pages, each waited for until it is quiet.
    test.slow();
    const phone = testInfo.project.name === "phone";
    await signIn(page);
    for (const [path] of TABS) {
      await open(page, path);
      if (theme === "dark") await goDark(page);
      expect.soft(await lowContrast(page.getByTestId("app-shell"), MIN_CONTRAST), path).toEqual([]);
    }
    await open(page, "/overview");
    if (theme === "dark") await goDark(page);
    await expect(page.getByRole("main").locator(CARDS).first()).toBeVisible();
    const menu = await openMenu(page, phone);
    expect(await lowContrast(menu, MIN_CONTRAST), "menu").toEqual([]);
  });
}

test("with less transparency asked for, the surfaces are opaque and not blurred", async ({
  page,
}, testInfo) => {
  const phone = testInfo.project.name === "phone";
  // Playwright has no setting for this media feature; Chromium takes it over its own protocol.
  const session = await page.context().newCDPSession(page);
  await session.send("Emulation.setEmulatedMedia", {
    features: [{ name: "prefers-reduced-transparency", value: "reduce" }],
  });
  await signIn(page);
  await open(page, "/overview");
  if (phone) {
    await expectPlain(page.getByTestId("app-shell").locator("header"), "phone header");
    await expectPlain(page.locator("nav[aria-label=Main]:visible"), "bottom bar");
  } else {
    await expectPlain(page.locator("aside"), "sidebar");
  }
  await expectPlain(page.getByRole("main").locator(CARDS).first(), "card");
  const menu = await openMenu(page, phone);
  await expectPlain(menu, "menu");
  expect(await lowContrast(menu, MIN_CONTRAST), "menu").toEqual([]);
});
