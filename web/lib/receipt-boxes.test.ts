import { describe, expect, it } from "vitest";

import {
  boxStyle,
  boxesProblem,
  fromPoints,
  moveBox,
  orderBoxes,
  overlap,
  parseBox,
  parseReceipts,
  resizeBox,
  toPoint,
} from "./receipt-boxes";

const left = { left: 60, top: 100, right: 440, bottom: 900 };
const right = { left: 560, top: 100, right: 940, bottom: 900 };

describe("receipt boxes (S-34.12)", () => {
  it("reads a pointer's position in thousandths of the page, kept on it", () => {
    const rect = { left: 100, top: 50, width: 400, height: 200 };
    expect(toPoint(300, 150, rect)).toEqual({ x: 500, y: 500 });
    expect(toPoint(0, 400, rect)).toEqual({ x: 0, y: 1000 });
    expect(toPoint(10, 10, { ...rect, width: 0 })).toEqual({ x: 0, y: 0 });
  });

  it("draws a box between two points in either order, and a tap draws none", () => {
    expect(fromPoints({ x: 440, y: 900 }, { x: 60, y: 100 })).toEqual(left);
    expect(fromPoints({ x: 100, y: 100 }, { x: 110, y: 400 })).toBeNull();
  });

  it("moves a box, keeping it whole on the page", () => {
    expect(moveBox(left, 10, -20)).toEqual({ left: 70, top: 80, right: 450, bottom: 880 });
    expect(moveBox(left, -500, 500)).toEqual({ left: 0, top: 200, right: 380, bottom: 1000 });
  });

  it("resizes a box from a corner, the opposite corner staying", () => {
    expect(resizeBox(left, "top-left", { x: 20, y: 50 })).toEqual({ ...left, left: 20, top: 50 });
    expect(resizeBox(left, "bottom-right", { x: 500, y: 950 })).toEqual({
      ...left,
      right: 500,
      bottom: 950,
    });
    // Dragged past the opposite corner: the box turns over rather than vanishing.
    expect(resizeBox(left, "top-left", { x: 600, y: 950 })).toEqual({
      left: 440,
      top: 900,
      right: 600,
      bottom: 950,
    });
    expect(resizeBox(left, "top-left", { x: 435, y: 895 })).toEqual(left); // too small: kept
  });

  it("says what stops the boxes being saved, as the API would", () => {
    expect(boxesProblem([left, right])).toBeNull();
    expect(boxesProblem([])).toBe("Draw a box around each receipt");
    expect(boxesProblem([left, { left: 600, top: 100, right: 650, bottom: 150 }])).toBe(
      "Receipt 2 is too small. Draw its box around the whole receipt",
    );
    expect(boxesProblem([left, { ...left, left: 100 }])).toBe(
      "Two boxes overlap. Draw one box per receipt",
    );
    expect(overlap(left, right)).toBe(0);
  });

  it("numbers boxes in reading order: rows from the top, left to right", () => {
    const upperRight = { left: 500, top: 10, right: 900, bottom: 380 };
    const upperLeft = { left: 0, top: 40, right: 400, bottom: 400 };
    const lower = { left: 100, top: 600, right: 500, bottom: 950 };
    expect(orderBoxes([lower, upperRight, upperLeft])).toEqual([upperLeft, upperRight, lower]);
  });

  it("places a box over the page in percent", () => {
    expect(boxStyle(left)).toEqual({ left: "6%", top: "10%", width: "38%", height: "80%" });
  });

  it("reads boxes from the API, dropping ones that don't fit", () => {
    expect(parseBox(left)).toEqual(left);
    expect(parseBox({ ...left, right: 10 })).toBeNull();
    expect(parseBox({ ...left, bottom: 1001 })).toBeNull();
    expect(parseBox(null)).toBeNull();
    expect(
      parseReceipts({ page_width: 1800, page_height: 1300, boxes: [right, "x", left] }),
    ).toEqual({ width: 1800, height: 1300, boxes: [left, right] });
    expect(parseReceipts(null)).toEqual({ width: null, height: null, boxes: [] });
  });
});
