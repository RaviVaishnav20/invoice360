import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { offScale, offScaleIn, TEXT_SIZES, themeSizes } from "./type-scale";

const WEB = fileURLToPath(new URL("../", import.meta.url));

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sources(path);
    return /\.tsx?$/.test(entry.name) ? [path] : [];
  });
}

describe("offScale", () => {
  it.each(["text-xs", "text-sm", "text-base", "text-2xl", "font-normal", "font-semibold"])(
    "allows %s",
    (className) => expect(offScale(className)).toBeNull(),
  );

  it.each(["text-lg", "text-xl", "text-3xl", "text-[10px]", "text-[11px]", "text-[0.8rem]"])(
    "refuses %s",
    (className) => expect(offScale(className)).toMatch(/not one of the four sizes/),
  );

  it("refuses an arbitrary size given as a length", () => {
    expect(offScale("text-[length:var(--size)]")).not.toBeNull();
    expect(offScale("text-[.8rem]")).not.toBeNull();
  });

  it("keeps the weights to regular and semibold, with medium left to the label roles", () => {
    expect(offScale("font-medium")).toMatch(/medium is for labels/);
    expect(offScale("font-bold")).toMatch(/regular and semibold/);
    expect(offScale("font-light")).not.toBeNull();
    expect(offScale("font-[450]")).not.toBeNull();
  });

  it("refuses a line height of its own", () => {
    expect(offScale("leading-none")).toMatch(/comes with the size/);
    expect(offScale("leading-5")).not.toBeNull();
    expect(offScale("leading-[1.1]")).not.toBeNull();
    expect(offScale("text-sm/6")).toMatch(/comes with the size/);
  });

  it("looks past variants and important marks", () => {
    expect(offScale("sm:text-xl")).not.toBeNull();
    expect(offScale("file:font-medium")).not.toBeNull();
    expect(offScale("!text-lg")).not.toBeNull();
    expect(offScale("md:text-sm")).toBeNull();
  });

  it("leaves colours, alignment, families and other classes alone", () => {
    for (const className of [
      "text-muted-foreground",
      "text-foreground/50",
      "text-[var(--sea)]",
      "text-[color:var(--sea)]",
      "text-[#fff]",
      "text-left",
      "text-balance",
      "font-mono",
      "font-sans",
      "field-label",
      "tracking-tight",
    ]) {
      expect(offScale(className), className).toBeNull();
    }
  });
});

describe("offScaleIn", () => {
  it("finds classes inside any string, with their line", () => {
    const found = offScaleIn('const a = "text-sm";\nconst b = cn("text-lg md:font-medium", c);');
    expect(found.map((f) => [f.line, f.text])).toEqual([
      [2, "text-lg"],
      [2, "md:font-medium"],
    ]);
  });

  it("finds a literal font size or weight off the scale, as a prop or a style", () => {
    expect(offScaleIn("<XAxis fontSize={11} />")).toHaveLength(1);
    expect(offScaleIn("<Legend wrapperStyle={{ fontSize: 13 }} />")).toHaveLength(1);
    expect(offScaleIn('<p style={{ fontSize: "0.8rem" }} />')).toHaveLength(1);
    expect(offScaleIn("<text fontWeight={700} />")).toHaveLength(1);
    expect(offScaleIn("<XAxis fontSize={12} />")).toHaveLength(0);
    expect(offScaleIn("<text fontSize={12} fontWeight={on ? 600 : 500} />")).toHaveLength(0);
    expect(offScaleIn("<text fontSize={size} />")).toHaveLength(0);
  });
});

describe("the web app", () => {
  const css = readFileSync(join(WEB, "app/globals.css"), "utf8");

  it("defines the four sizes and no other, each with a line height on the 8px grid", () => {
    expect(css).toContain("--text-*: initial;");
    expect(themeSizes(css)).toEqual(
      TEXT_SIZES.map(({ name, size, lineHeight }) => ({ name, size, lineHeight })),
    );
    for (const { lineHeight } of TEXT_SIZES) expect(lineHeight % 8).toBe(0);
  });

  it("has no text size, weight or line height off the type scale", () => {
    const found = ["app", "components"].flatMap((dir) =>
      sources(join(WEB, dir)).flatMap((path) =>
        offScaleIn(readFileSync(path, "utf8")).map(
          (f) => `${relative(WEB, path)}:${f.line} ${f.text} (${f.reason})`,
        ),
      ),
    );
    expect(found).toEqual([]);
  });
});
