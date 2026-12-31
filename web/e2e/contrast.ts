import type { Locator } from "@playwright/test";

/** WCAG AA for body text. */
export const MIN_CONTRAST = 4.5;

export type Low = { text: string; ratio: number; color: string; on: string };

/**
 * The text inside `scope` whose contrast with what is painted behind it is under `min`. What is
 * behind is each ancestor's fill laid over the next, down to the page, so a see-through surface
 * counts as it is drawn over the page's own colour.
 *
 * The page has a glow behind it (S-35.5), so its colour is not one colour. Text over the page is
 * measured against each the page can be: bare, under each of the glow's colours at its strongest,
 * and under all of them at once, which is more than any point of the screen gets. The lowest
 * ratio counts.
 */
export async function lowContrast(scope: Locator, min: number): Promise<Low[]> {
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

    // Every colour the page can be: its own, and with the glow over it.
    const page = over(rgba(getComputedStyle(document.body).backgroundColor), [255, 255, 255, 1]);
    const pages: Rgba[] = [page];
    const glow = document.querySelector<HTMLElement>("[data-testid=ambient-light]");
    if (glow && getComputedStyle(glow).display !== "none") {
      const root = getComputedStyle(document.documentElement);
      const colours = ["--ambient-1", "--ambient-2", "--ambient-3"]
        .map((name) => root.getPropertyValue(name).trim())
        .filter(Boolean)
        .map(rgba);
      for (const colour of colours) pages.push(over(colour, page));
      pages.push(colours.reduce((under, colour) => over(colour, under), page));
    }

    /** The fills between `el` and the page, top first, and whether the page shows through. */
    const fillsOver = (el: Element): { fills: Rgba[]; onPage: boolean } => {
      const fills: Rgba[] = [];
      for (let node: Element | null = el; node; node = node.parentElement) {
        if (node === document.body) return { fills, onPage: true };
        const fill = rgba(getComputedStyle(node).backgroundColor);
        if (fill[3] > 0) fills.push(fill);
        if (fill[3] === 1) return { fills, onPage: false };
      }
      return { fills, onPage: true };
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
        const colour = rgba(el instanceof SVGElement ? style.fill : style.color);
        const { fills, onPage } = fillsOver(el);
        let worst: { ratio: number; background: Rgba } | null = null;
        for (const base of onPage ? pages : [[255, 255, 255, 1] as Rgba]) {
          const background = fills.reduceRight((under, top) => over(top, under), base);
          const ink = over(colour, background);
          const [light, dark] = [luminance(ink), luminance(background)].sort((a, b) => b - a);
          const ratio = (light + 0.05) / (dark + 0.05);
          if (!worst || ratio < worst.ratio) worst = { ratio, background };
        }
        if (worst && worst.ratio < min) {
          found.push({
            text: text.slice(0, 40),
            ratio: Math.round(worst.ratio * 100) / 100,
            color: style.color,
            on: `rgb(${worst.background.slice(0, 3).map(Math.round).join(" ")})`,
          });
        }
      }
    }
    return found;
  }, min);
}
