import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { block } from "./surfaces";

const WEB = fileURLToPath(new URL("../", import.meta.url));
const GLOWS = ["--ambient-1", "--ambient-2", "--ambient-3"];

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sources(path);
    return /\.tsx?$/.test(entry.name) ? [path] : [];
  });
}

// Ambient light (S-35.5): the glow behind every page. `e2e/ambient.spec.ts` measures what the
// browser draws; this holds the stylesheet and where the glow is used.
describe("the ambient light", () => {
  const css = readFileSync(join(WEB, "app/globals.css"), "utf8");
  const rule = block(css, "@utility ambient-light ");

  it.each([":root {", ".dark {"])("has its colours, each see-through, in %s", (theme) => {
    const tokens = block(css, theme) ?? "";
    for (const name of GLOWS) {
      const value = new RegExp(`${name}: (oklch\\([^)]*\\));`).exec(tokens)?.[1];
      expect(value, `${name} in ${theme}`).toBeDefined();
      // A share of the page shows through even where the glow is strongest.
      const alpha = Number(/\/ (\d+)%\)/.exec(value ?? "")?.[1]);
      expect(alpha, `${name} in ${theme}`).toBeGreaterThan(0);
      expect(alpha, `${name} in ${theme}`).toBeLessThanOrEqual(50);
    }
  });

  it("is fixed behind the page and takes no pointer events", () => {
    expect(rule).not.toBeNull();
    expect(rule).toContain("position: fixed;");
    expect(rule).toContain("inset: 0;");
    expect(rule).toMatch(/z-index: -\d+;/);
    expect(rule).toContain("pointer-events: none;");
  });

  it("is one gradient for each colour, fading to nothing", () => {
    const gradients = rule?.match(/radial-gradient\([^;]*?transparent\)/g) ?? [];
    expect(gradients).toHaveLength(GLOWS.length);
    GLOWS.forEach((name, index) => expect(gradients[index]).toContain(`var(${name})`));
  });

  it("is still: no animation, transition or filter", () => {
    expect(rule).not.toMatch(/animation|transition|filter|transform/);
  });

  it("is drawn once, by the root layout", () => {
    const used = ["app", "components"].flatMap((dir) =>
      sources(join(WEB, dir))
        .filter((path) => /(?<![\w-])ambient-light(?![\w-])/.test(readFileSync(path, "utf8")))
        .map((path) => relative(WEB, path)),
    );
    expect(used).toEqual(["app/layout.tsx"]);
  });
});
