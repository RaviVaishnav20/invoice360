/**
 * The type scale (S-35.3): four text sizes for the whole app and two weights. The sizes are set
 * in `app/globals.css`, each with a line height on the 8px grid, and Tailwind's other sizes are
 * removed there. Medium weight belongs to the label roles (`field-label`, `table-head`,
 * `label-text`), so a component never asks for it by class.
 */

/** The four sizes, smallest first: the class, its role, and its size and line height in pixels. */
export const TEXT_SIZES = [
  { name: "xs", role: "label", size: 12, lineHeight: 16 },
  { name: "sm", role: "body", size: 14, lineHeight: 24 },
  { name: "base", role: "section title", size: 16, lineHeight: 24 },
  { name: "2xl", role: "page title", size: 24, lineHeight: 32 },
] as const;

const SIZE_NAMES = new Set<string>(TEXT_SIZES.map((s) => s.name));
const PIXEL_SIZES = new Set<number>(TEXT_SIZES.map((s) => s.size));

/** Regular and semibold as classes; medium is drawn only where a label is (SVG text). */
const WEIGHT_CLASSES = new Set(["normal", "semibold"]);
const INLINE_WEIGHTS = new Set([400, 500, 600]);

/** `text-sm`, `text-3xl`, `text-[11px]`, `text-[length:…]`, each with an optional `/line-height`. */
const SIZE = String.raw`text-(xs|sm|base|lg|xl|\d+xl|\[(?:length:)?[\d.][^\]\s]*\]|\[length:[^\]\s]*\])(\/[^\s"'\`]+)?`;
const WEIGHT = String.raw`font-(thin|extralight|light|normal|medium|semibold|bold|extrabold|black|\[\d+\])`;
const LEADING = String.raw`leading-(?:\[[^\]\s]+\]|[\w.]+)`;

const CLASS = new RegExp(`^!?(?:${SIZE}|${WEIGHT}|(${LEADING}))!?$`);

/** A type class anywhere in a source text, with its variants (`md:`, `file:`). */
const CLASS_IN_TEXT = new RegExp(
  String.raw`(?<![\w-])(?:[a-z0-9@*-]+(?:\[[^\]\s]*\])?(?:\/[a-z-]+)?:)*!?(?:${SIZE}|${WEIGHT}|${LEADING})!?(?![\w.-])`,
  "g",
);

/** Removes the variants in front of a class: `md:file:text-sm` → `text-sm`. */
function withoutVariants(className: string): string {
  let depth = 0;
  let start = 0;
  for (let i = 0; i < className.length; i += 1) {
    const char = className[i];
    if (char === "[" || char === "(") depth += 1;
    else if (char === "]" || char === ")") depth -= 1;
    else if (char === ":" && depth === 0) start = i + 1;
  }
  return className.slice(start);
}

/**
 * Why a class is off the type scale, or null when it is on it (or isn't a type class at all).
 */
export function offScale(className: string): string | null {
  const match = CLASS.exec(withoutVariants(className));
  if (!match) return null;
  const [, size, lineHeight, weight, leading] = match;
  if (leading) return "the line height comes with the size";
  if (weight) {
    if (WEIGHT_CLASSES.has(weight)) return null;
    return weight === "medium"
      ? "medium is for labels; use field-label, table-head or label-text"
      : "the weights are regular and semibold";
  }
  if (lineHeight) return "the line height comes with the size";
  return SIZE_NAMES.has(size) ? null : "not one of the four sizes (xs, sm, base, 2xl)";
}

const INLINE = /\b(fontSize|fontWeight)\s*[=:]\s*\{?\s*(\d+(?:\.\d+)?|"[^"]*"|'[^']*')/g;

function pixels(literal: string): number | null {
  if (/^\d/.test(literal)) return Number(literal);
  const length = /^["'](\d*\.?\d+)(px|rem)?["']$/.exec(literal);
  if (!length) return null;
  return Number(length[1]) * (length[2] === "rem" ? 16 : 1);
}

export type Finding = { line: number; text: string; reason: string };

/** Every type class off the scale and literal font size or weight (a prop or a style) in a file. */
export function offScaleIn(source: string): Finding[] {
  const findings: Finding[] = [];
  source.split("\n").forEach((text, index) => {
    for (const [className] of text.matchAll(CLASS_IN_TEXT)) {
      const reason = offScale(className);
      if (reason) findings.push({ line: index + 1, text: className, reason });
    }
    for (const [whole, property, literal] of text.matchAll(INLINE)) {
      const value = pixels(literal);
      if (value === null) continue;
      if (property === "fontSize" && !PIXEL_SIZES.has(value)) {
        findings.push({
          line: index + 1,
          text: whole,
          reason: `${value}px is not one of the four sizes`,
        });
      }
      if (property === "fontWeight" && !INLINE_WEIGHTS.has(value)) {
        findings.push({
          line: index + 1,
          text: whole,
          reason: "the weights are regular and semibold",
        });
      }
    }
  });
  return findings;
}

/** The sizes a stylesheet's `@theme` defines: `--text-sm: 0.875rem` with its line height. */
export function themeSizes(
  css: string,
): { name: string; size: number; lineHeight: number | null }[] {
  const px = (value: string) => parseFloat(value) * (value.trim().endsWith("rem") ? 16 : 1);
  const lineHeights = new Map(
    Array.from(css.matchAll(/--text-([\w-]+?)--line-height:\s*([^;]+);/g), (m) => [m[1], px(m[2])]),
  );
  return Array.from(css.matchAll(/--text-([a-z0-9]+):\s*([\d.]+(?:rem|px));/g), (m) => ({
    name: m[1],
    size: px(m[2]),
    lineHeight: lineHeights.get(m[1]) ?? null,
  }));
}
