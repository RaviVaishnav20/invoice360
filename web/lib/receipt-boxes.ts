// "Mark the receipts" (S-34.12): boxes drawn on a photo or page holding several receipts, each
// cropped into a part of its own. A box is in thousandths of the page's width and height, as the
// API keeps it, so it doesn't depend on how large the page is shown.

export type Box = { left: number; top: number; right: number; bottom: number };
export type Point = { x: number; y: number };
export type Corner = "top-left" | "top-right" | "bottom-left" | "bottom-right";

export const SCALE = 1000;
/** A drag shorter than this (thousandths) is a tap, not a box. */
export const MIN_DRAG = 20;
/** The smallest box the API takes: its share of the page. */
export const MIN_AREA = 0.01;
/** Boxes overlapping more than this (intersection over union) are not two receipts. */
export const MAX_OVERLAP = 0.2;
export const MAX_BOXES = 20;

const clamp = (value: number) => Math.min(Math.max(Math.round(value), 0), SCALE);

/** A point in thousandths of `rect` (the page as shown), from a pointer's position. */
export function toPoint(
  clientX: number,
  clientY: number,
  rect: { left: number; top: number; width: number; height: number },
): Point {
  if (rect.width <= 0 || rect.height <= 0) return { x: 0, y: 0 };
  return {
    x: clamp(((clientX - rect.left) / rect.width) * SCALE),
    y: clamp(((clientY - rect.top) / rect.height) * SCALE),
  };
}

/** The box between two points, in either order; null for a tap. */
export function fromPoints(a: Point, b: Point): Box | null {
  const box = {
    left: clamp(Math.min(a.x, b.x)),
    top: clamp(Math.min(a.y, b.y)),
    right: clamp(Math.max(a.x, b.x)),
    bottom: clamp(Math.max(a.y, b.y)),
  };
  return box.right - box.left < MIN_DRAG || box.bottom - box.top < MIN_DRAG ? null : box;
}

/** `box` moved by `dx`, `dy`, kept whole on the page. */
export function moveBox(box: Box, dx: number, dy: number): Box {
  const width = box.right - box.left;
  const height = box.bottom - box.top;
  const left = Math.min(Math.max(Math.round(box.left + dx), 0), SCALE - width);
  const top = Math.min(Math.max(Math.round(box.top + dy), 0), SCALE - height);
  return { left, top, right: left + width, bottom: top + height };
}

/** `box` with `corner` dragged to `to`; the opposite corner stays. Never smaller than a tap. */
export function resizeBox(box: Box, corner: Corner, to: Point): Box {
  const fixed: Point = {
    x: corner.endsWith("left") ? box.right : box.left,
    y: corner.startsWith("top") ? box.bottom : box.top,
  };
  return fromPoints(fixed, to) ?? box;
}

export const area = (box: Box) =>
  ((box.right - box.left) * (box.bottom - box.top)) / (SCALE * SCALE);

/** Intersection over union of two boxes. */
export function overlap(a: Box, b: Box): number {
  const width = Math.min(a.right, b.right) - Math.max(a.left, b.left);
  const height = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
  if (width <= 0 || height <= 0) return 0;
  const inter = width * height;
  const union =
    (a.right - a.left) * (a.bottom - a.top) + (b.right - b.left) * (b.bottom - b.top) - inter;
  return inter / union;
}

/** Why the boxes can't be saved yet, as the API would say; null when they can. */
export function boxesProblem(boxes: readonly Box[]): string | null {
  if (boxes.length === 0) return "Draw a box around each receipt";
  if (boxes.length > MAX_BOXES) return `Mark at most ${MAX_BOXES} receipts`;
  const small = boxes.findIndex((b) => area(b) < MIN_AREA);
  if (small >= 0) return `Receipt ${small + 1} is too small. Draw its box around the whole receipt`;
  for (let i = 0; i < boxes.length; i++)
    for (let j = i + 1; j < boxes.length; j++)
      if (overlap(boxes[i], boxes[j]) > MAX_OVERLAP)
        return "Two boxes overlap. Draw one box per receipt";
  return null;
}

/** Boxes in reading order: rows from the top, left to right in a row (as the API numbers them).
 * A box is in the row of the boxes before it when its middle is level with the first of them. */
export function orderBoxes<T extends Box>(boxes: readonly T[]): T[] {
  const rows: T[][] = [];
  for (const box of [...boxes].sort((a, b) => a.top - b.top || a.left - b.left)) {
    const middle = (box.top + box.bottom) / 2;
    const row = rows.at(-1);
    if (row && row[0].top <= middle && middle <= row[0].bottom) row.push(box);
    else rows.push([box]);
  }
  return rows.flatMap((row) => row.sort((a, b) => a.left - b.left));
}

/** CSS placing `box` over the page, in percent. */
export function boxStyle(box: Box): { left: string; top: string; width: string; height: string } {
  const pct = (n: number) => `${n / 10}%`;
  return {
    left: pct(box.left),
    top: pct(box.top),
    width: pct(box.right - box.left),
    height: pct(box.bottom - box.top),
  };
}

const coord = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= SCALE
    ? Math.round(value)
    : null;

/** A box from the API; null when it isn't one. */
export function parseBox(value: unknown): Box | null {
  if (typeof value !== "object" || value === null) return null;
  const v = value as Record<string, unknown>;
  const [left, top, right, bottom] = [v.left, v.top, v.right, v.bottom].map(coord);
  if (left === null || top === null || right === null || bottom === null) return null;
  if (right <= left || bottom <= top) return null;
  return { left, top, right, bottom };
}

/** `GET /documents/{id}/receipts` → the page's size and the boxes to start from. */
export function parseReceipts(body: unknown): {
  width: number | null;
  height: number | null;
  boxes: Box[];
} {
  const d = typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {};
  const size = (value: unknown) => (typeof value === "number" && value > 0 ? value : null);
  const boxes = Array.isArray(d.boxes)
    ? d.boxes.flatMap((b: unknown) => {
        const box = parseBox(b);
        return box ? [box] : [];
      })
    : [];
  return { width: size(d.page_width), height: size(d.page_height), boxes: orderBoxes(boxes) };
}

export const receiptsUrl = (id: string) => `/documents/${encodeURIComponent(id)}/receipts`;
