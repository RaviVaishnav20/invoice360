/**
 * The eight-point grid (S-35.2): every gap, padding, margin, fixed height and offset is a multiple
 * of 8px, with 4px allowed inside a control (icon to text, label to field). In Tailwind's scale
 * one step is 4px, so the values allowed are 0, 1 and the even numbers.
 */

/** The named spacings of `app/globals.css`: one for each job. */
export const NAMED_SPACING = ["page", "section", "card", "row", "field"] as const;

/** Utilities the grid applies to. Widths are left out: columns follow their content. */
const PROPERTY =
  "(?:p[xytrblse]?|m[xytrblse]?|gap(?:-[xy])?|space-[xy]|scroll-[mp][xytrblse]?|h|min-h|max-h|size|top|right|bottom|left|start|end|inset(?:-[xyse])?)";

const VALUE = String.raw`(?:\[[^\]\s]+\]|\d+(?:\.\d+)?|px)`;

const CLASS = new RegExp(`^!?-?(${PROPERTY})-(${VALUE})!?$`);

/** A spacing class anywhere in a source text, with its variants (`md:`, `has-[…]:`). */
const CLASS_IN_TEXT = new RegExp(
  String.raw`(?<![\w-])(?:[a-z0-9@*-]+(?:\[[^\]\s]*\])?(?:\/[a-z-]+)?:)*!?-?${PROPERTY}-${VALUE}(?![\w./-])`,
  "g",
);

/** Lengths that can't sit on a grid: a share of the screen, of a container, or a device inset. */
const RELATIVE = /vh|vw|vmin|vmax|cq[whib]|%|env\(|var\(|fr\b/;

/** Only a hairline is one pixel: a rule or a divider, which is a height or a size. */
const HAIRLINE = new Set(["h", "size"]);

/** Icons and dots sit inside a control, on its 4px step: `size-3` to `size-6` (12 to 24px). */
const LARGEST_ICON = 6;

/**
 * Removes the variants in front of a class, such as a breakpoint and a `has-` selector before
 * `px-3`, leaving `px-3`. (An example class written out here would be built into the CSS.)
 */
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
 * Why a class is off the grid, or null when it is on it (or isn't a spacing class at all).
 */
export function offGrid(className: string): string | null {
  const match = CLASS.exec(withoutVariants(className));
  if (!match) return null;
  const [, property, value] = match;
  if (value === "px") {
    return HAIRLINE.has(property) ? null : "1px is only for a hairline's height";
  }
  if (value.startsWith("[")) {
    return RELATIVE.test(value) ? null : "an arbitrary length; use a step of the grid";
  }
  const steps = Number(value);
  if (property === "size" && Number.isInteger(steps) && steps <= LARGEST_ICON) return null;
  if (steps === 0 || steps === 1 || (Number.isInteger(steps) && steps % 2 === 0)) return null;
  return `${steps * 4}px is not a multiple of 8`;
}

const INLINE_STYLE =
  /\b(padding\w*|margin\w*|gap|rowGap|columnGap|height|minHeight|maxHeight)\s*:\s*(\d+(?:\.\d+)?|"[^"]*"|'[^']*')/g;

function pixels(literal: string): number | null {
  if (/^\d/.test(literal)) return Number(literal);
  const length = /^["'](\d*\.?\d+)(px|rem)["']$/.exec(literal);
  if (!length) return null;
  return Number(length[1]) * (length[2] === "rem" ? 16 : 1);
}

export type Finding = { line: number; text: string; reason: string };

/** Every off-grid spacing class and literal inline spacing style in a source file. */
export function offGridIn(source: string): Finding[] {
  const findings: Finding[] = [];
  source.split("\n").forEach((text, index) => {
    for (const [className] of text.matchAll(CLASS_IN_TEXT)) {
      const reason = offGrid(className);
      if (reason) findings.push({ line: index + 1, text: className, reason });
    }
    if (!text.includes("style=")) return;
    for (const [whole, , literal] of text.matchAll(INLINE_STYLE)) {
      const size = pixels(literal);
      if (size !== null && size !== 4 && size % 8 !== 0) {
        findings.push({ line: index + 1, text: whole, reason: `${size}px is not a multiple of 8` });
      }
    }
  });
  return findings;
}
