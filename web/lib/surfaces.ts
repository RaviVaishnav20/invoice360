/**
 * The surface levels (S-35.4): the page, a card or panel on it, and what floats over both
 * (sidebar, phone header and bottom bar, menus, sheets, the selection bar). Each level's fill,
 * border colour, shadow and blur are set in `app/globals.css` and come with its utility, so a
 * component never builds a surface from a fill and a blur of its own.
 */

/** The three levels, lowest first, with the utility that draws each. */
export const SURFACES = [
  { name: "page", utility: "surface-page", blurred: false },
  { name: "card", utility: "surface-card", blurred: true },
  { name: "float", utility: "surface-float", blurred: true },
] as const;

/** `backdrop-blur`, `backdrop-saturate-150`, `backdrop-filter`, `backdrop-[…]`. */
const BACKDROP = /^backdrop-[\w[\]().%-]+$/;
/** The fill of a level used directly: `bg-card`, `bg-popover/95`, `bg-sidebar`. */
const LEVEL_FILL = /^bg-(card|popover|sidebar)(\/[\w.[\]%]+)?$/;
/** The page's fill made see-through: `bg-background/80`. */
const SEE_THROUGH_PAGE = /^bg-background\/[\w.[\]%]+$/;

/** A class in a source text, with its variants (`md:`, `supports-[backdrop-filter]:`). */
const CLASS_IN_TEXT =
  /(?<![\w-])(?:[a-z0-9@*-]+(?:\[[^\]\s]*\])?(?:\/[a-z-]+)?:)*!?(?:backdrop-[\w[\]().%-]+|bg-(?:card|popover|sidebar|background)(?:\/[\w.[\]%]+)?)!?(?![\w./-])/g;

/** Removes the variants in front of a class: `md:hover:bg-card` → `bg-card`. */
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

/** Why a class is a hand-made surface, or null when it isn't one. */
export function handMade(className: string): string | null {
  const bare = withoutVariants(className).replace(/^!|!$/g, "");
  if (BACKDROP.test(bare)) return "the blur comes with surface-card or surface-float";
  if (LEVEL_FILL.test(bare)) return "use surface-card or surface-float, not the fill of a level";
  if (SEE_THROUGH_PAGE.test(bare)) return "what is see-through is a surface; use surface-float";
  return null;
}

export type Finding = { line: number; text: string; reason: string };

/** Every hand-made surface in a file. */
export function handMadeIn(source: string): Finding[] {
  const findings: Finding[] = [];
  source.split("\n").forEach((text, index) => {
    for (const [className] of text.matchAll(CLASS_IN_TEXT)) {
      const reason = handMade(className);
      if (reason) findings.push({ line: index + 1, text: className, reason });
    }
  });
  return findings;
}

/** The body of the first rule in a stylesheet that opens with `opening`, braces matched. */
export function block(css: string, opening: string): string | null {
  const start = css.indexOf(opening);
  if (start === -1) return null;
  const open = css.indexOf("{", start);
  let depth = 0;
  for (let i = open; i < css.length; i += 1) {
    if (css[i] === "{") depth += 1;
    else if (css[i] === "}") {
      depth -= 1;
      if (depth === 0) return css.slice(open + 1, i);
    }
  }
  return null;
}
