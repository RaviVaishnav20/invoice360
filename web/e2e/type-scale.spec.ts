import { expect, test, type Page } from "@playwright/test";

import { TABS } from "./tabs";
import { SIGN_IN_TIMEOUT } from "./timeouts";

// Seeded by `python -m app.cli seed-e2e` (run by `make e2e`).
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER = "e2e-user@example.com";

/** The four sizes of `app/globals.css`: label, body, section title, page title. */
const SIZES = [12, 14, 16, 24];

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

type Text = { text: string; size: number; weight: number; lineHeight: number | null };

/** Every piece of text the page shows (shell included), with the type it is drawn in. */
async function visibleText(page: Page): Promise<Text[]> {
  return page.locator("body").evaluate((body) => {
    const found: Text[] = [];
    const fields = "input:not([type=checkbox]):not([type=radio]), textarea, select";
    for (const el of Array.from(body.querySelectorAll<HTMLElement>("*"))) {
      const own = Array.from(el.childNodes)
        .filter((node) => node.nodeType === Node.TEXT_NODE)
        .map((node) => node.textContent?.trim() ?? "")
        .join(" ")
        .trim();
      const text = el.matches(fields) ? `<${el.tagName.toLowerCase()}>` : own;
      if (!text || !el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) {
        continue;
      }
      // Text for screen readers only is clipped to a 1px box (a chart's table of figures).
      if (el.closest(".sr-only")) continue;
      const style = getComputedStyle(el);
      const lineHeight = parseFloat(style.lineHeight);
      found.push({
        text: text.slice(0, 40),
        size: parseFloat(style.fontSize),
        weight: Number(style.fontWeight),
        // SVG text has no line box.
        lineHeight: el instanceof SVGElement || Number.isNaN(lineHeight) ? null : lineHeight,
      });
    }
    return found;
  });
}

// The four-size type scale (S-35.3). `lib/type-scale.test.ts` checks the classes; this measures
// what the browser drew.
test("the visible text of each tab uses at most four font sizes, two weights and line heights on the grid", async ({
  page,
}) => {
  // Eleven pages, each waited for until it is quiet.
  test.slow();
  await signIn(page);
  for (const [path] of [...TABS, ["/travel?view=map", ""]]) {
    await open(page, path);
    const texts = await visibleText(page);
    expect(texts.length, path).toBeGreaterThan(0);
    expect
      .soft(
        texts.filter((t) => !SIZES.includes(t.size)).map((t) => `${t.size}px "${t.text}"`),
        `${path}: sizes`,
      )
      .toEqual([]);
    // Regular and semibold; medium only where a label is.
    expect
      .soft(
        texts
          .filter(
            (t) => !(t.weight === 400 || t.weight === 600 || (t.weight === 500 && t.size === 12)),
          )
          .map((t) => `${t.weight} at ${t.size}px "${t.text}"`),
        `${path}: weights`,
      )
      .toEqual([]);
    expect
      .soft(
        texts
          .filter((t) => t.lineHeight !== null && t.lineHeight % 8 !== 0)
          .map((t) => `${t.lineHeight}px at ${t.size}px "${t.text}"`),
        `${path}: line heights`,
      )
      .toEqual([]);
  }
});

test("headline figures are the page title's size", async ({ page }) => {
  await signIn(page);
  await open(page, "/overview");
  const title = page.getByRole("main").getByRole("heading", { level: 1 });
  const figure = page.getByTestId("card-range").locator("p").nth(1);
  await expect(title).toHaveCSS("font-size", "24px");
  await expect(figure).toHaveCSS("font-size", "24px");
  await expect(figure).toHaveCSS("font-weight", "600");
});

// At the page title's size an amount is wide: it must still fit the card it leads.
test("headline figures fit inside their cards", async ({ page }) => {
  await signIn(page);
  let measured = 0;
  for (const path of ["/overview", "/insights", "/recurring", "/travel"]) {
    await open(page, path);
    const figures = await page.getByRole("main").evaluate((main) =>
      Array.from(main.querySelectorAll<HTMLElement>("p, dd, span"))
        .filter((el) => el.checkVisibility() && getComputedStyle(el).fontSize === "24px")
        .map((el) => {
          const box = el.parentElement!.closest<HTMLElement>(".rounded-xl") ?? el.parentElement!;
          const range = document.createRange();
          range.selectNodeContents(el);
          return {
            text: el.textContent ?? "",
            lines: range.getClientRects().length,
            spill: Math.round(
              range.getBoundingClientRect().right - box.getBoundingClientRect().right,
            ),
          };
        }),
    );
    measured += figures.length;
    expect(
      figures.filter((f) => f.lines > 1 || f.spill > 0),
      path,
    ).toEqual([]);
  }
  expect(measured).toBeGreaterThan(0);
});
