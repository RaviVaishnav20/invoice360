import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { block, handMade, handMadeIn, SURFACES } from "./surfaces";

const WEB = fileURLToPath(new URL("../", import.meta.url));

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sources(path);
    return /\.tsx?$/.test(entry.name) ? [path] : [];
  });
}

describe("handMade", () => {
  it.each(["backdrop-blur", "backdrop-blur-sm", "backdrop-saturate-150", "backdrop-filter"])(
    "refuses %s",
    (className) => expect(handMade(className)).toMatch(/blur comes with/),
  );

  it.each(["bg-card", "bg-card/90", "bg-popover", "bg-sidebar", "bg-sidebar/80"])(
    "refuses %s",
    (className) => expect(handMade(className)).toMatch(/fill of a level/),
  );

  it("refuses the page's fill made see-through", () => {
    expect(handMade("bg-background/95")).toMatch(/see-through/);
    expect(handMade("bg-background/[0.8]")).not.toBeNull();
  });

  it("looks past variants and important marks", () => {
    expect(handMade("md:bg-card")).not.toBeNull();
    expect(handMade("supports-[backdrop-filter]:bg-background/80")).not.toBeNull();
    expect(handMade("!backdrop-blur")).not.toBeNull();
  });

  it("leaves the levels, tints and other fills alone", () => {
    for (const className of [
      "surface-page",
      "surface-card",
      "surface-float",
      "bg-background",
      "bg-muted",
      "bg-muted/40",
      "bg-sidebar-accent",
      "hover:bg-sidebar-accent",
      "text-card-foreground",
      "text-popover-foreground",
      "bg-black/30",
      "bg-transparent",
    ]) {
      expect(handMade(className), className).toBeNull();
    }
  });
});

describe("handMadeIn", () => {
  it("finds classes inside any string, with their line", () => {
    const found = handMadeIn(
      'const a = "surface-card";\nconst b = cn("bg-card/95 md:backdrop-blur bg-sidebar-accent", c);',
    );
    expect(found.map((f) => [f.line, f.text])).toEqual([
      [2, "bg-card/95"],
      [2, "md:backdrop-blur"],
    ]);
  });
});

describe("the web app", () => {
  const css = readFileSync(join(WEB, "app/globals.css"), "utf8");

  it("names the three levels, with a blur on the card and on what floats", () => {
    for (const { name, utility, blurred } of SURFACES) {
      const rule = block(css, `@utility ${utility} `);
      expect(rule, utility).not.toBeNull();
      expect(rule).toContain(`background-color: var(--surface-${name})`);
      expect(rule?.includes(`backdrop-filter: var(--surface-${name}-blur)`), utility).toBe(blurred);
    }
    for (const theme of [":root {", ".dark {"]) {
      const tokens = block(css, theme);
      for (const { name } of SURFACES) expect(tokens, theme).toContain(`--surface-${name}:`);
    }
  });

  it.each(["@media (prefers-reduced-transparency: reduce)", "@supports not ((backdrop-filter:"])(
    "falls back to opaque surfaces without blur in %s",
    (condition) => {
      const fallback = block(css, condition);
      for (const name of ["card", "float"]) {
        expect(fallback).toContain(`--surface-${name}: var(--surface-${name}-solid);`);
        expect(fallback).toContain(`--surface-${name}-blur: none;`);
      }
    },
  );

  it("has no hand-made surface", () => {
    const found = ["app", "components"].flatMap((dir) =>
      sources(join(WEB, dir)).flatMap((path) =>
        handMadeIn(readFileSync(path, "utf8")).map(
          (f) => `${relative(WEB, path)}:${f.line} ${f.text} (${f.reason})`,
        ),
      ),
    );
    expect(found).toEqual([]);
  });
});
