import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { NAMED_SPACING, offGrid, offGridIn } from "./spacing-grid";

const WEB = fileURLToPath(new URL("../", import.meta.url));

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sources(path);
    return /\.(tsx?|css)$/.test(entry.name) ? [path] : [];
  });
}

describe("offGrid", () => {
  it.each(["p-0", "gap-1", "px-2", "py-4", "mt-6", "h-8", "h-10", "size-4", "-mx-4", "pb-24"])(
    "allows %s",
    (className) => expect(offGrid(className)).toBeNull(),
  );

  it.each(["gap-0.5", "py-1.5", "px-2.5", "p-3", "py-3.5", "gap-5", "h-7", "h-9", "size-11"])(
    "refuses %s",
    (className) => expect(offGrid(className)).toMatch(/not a multiple of 8/),
  );

  it("looks past variants, negatives and important marks", () => {
    expect(offGrid("md:px-3")).not.toBeNull();
    expect(offGrid("has-data-[icon=inline-end]:pr-1.5")).not.toBeNull();
    expect(offGrid("[&_svg:not([class*='size-'])]:size-3.5")).not.toBeNull();
    expect(offGrid("-top-2.5")).not.toBeNull();
    expect(offGrid("!mt-3")).not.toBeNull();
    expect(offGrid("max-md:h-10")).toBeNull();
  });

  it("refuses an arbitrary fixed length but not one relative to the screen", () => {
    expect(offGrid("h-[34rem]")).not.toBeNull();
    expect(offGrid("pl-[6.5rem]")).not.toBeNull();
    expect(offGrid("h-[70vh]")).toBeNull();
    expect(offGrid("pb-[env(safe-area-inset-bottom)]")).toBeNull();
    expect(offGrid("max-h-[calc(100dvh-13rem)]")).toBeNull();
  });

  it("lets an icon sit on the 4px step, up to 24px", () => {
    expect(offGrid("size-3")).toBeNull();
    expect(offGrid("size-5")).toBeNull();
    expect(offGrid("size-3.5")).not.toBeNull();
    expect(offGrid("size-7")).not.toBeNull();
    expect(offGrid("h-5")).not.toBeNull();
  });

  it("keeps one pixel for hairlines", () => {
    expect(offGrid("h-px")).toBeNull();
    expect(offGrid("gap-px")).not.toBeNull();
  });

  it("leaves widths, named spacing and other classes alone", () => {
    expect(offGrid("w-9")).toBeNull();
    expect(offGrid("min-w-28")).toBeNull();
    expect(offGrid("text-3xl")).toBeNull();
    expect(offGrid("top-1/2")).toBeNull();
    for (const name of NAMED_SPACING) expect(offGrid(`gap-${name}`)).toBeNull();
  });
});

describe("offGridIn", () => {
  it("finds classes inside any string, with their line", () => {
    const found = offGridIn('const a = "flex gap-2";\nconst b = cn("px-3 md:py-1.5", c);');
    expect(found.map((f) => [f.line, f.text])).toEqual([
      [2, "px-3"],
      [2, "md:py-1.5"],
    ]);
  });

  it("finds literal inline spacing, not computed spacing or fractions", () => {
    expect(offGridIn('<div style={{ paddingLeft: "0.75rem" }} />')).toHaveLength(1);
    expect(offGridIn("<div style={{ height: 20 }} />")).toHaveLength(1);
    expect(offGridIn("<div style={{ height: 24, gap: 4 }} />")).toHaveLength(0);
    expect(offGridIn("<div style={{ height: `${bar}px` }} />")).toHaveLength(0);
    expect(offGridIn('<div className="top-1/2 left-1/2" />')).toHaveLength(0);
  });
});

describe("the web app", () => {
  it("has no spacing off the eight-point grid", () => {
    const found = ["app", "components"].flatMap((dir) =>
      sources(join(WEB, dir)).flatMap((path) =>
        offGridIn(readFileSync(path, "utf8")).map(
          (f) => `${relative(WEB, path)}:${f.line} ${f.text} (${f.reason})`,
        ),
      ),
    );
    expect(found).toEqual([]);
  });
});
