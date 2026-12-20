import { describe, expect, it } from "vitest";

import { MAX_LONG_EDGE, MIN_SHORT_EDGE, jpegName, shouldCompress, targetSize } from "./compress";

describe("targetSize", () => {
  it("shrinks a landscape photo to a 2000 px long edge", () => {
    expect(targetSize(4000, 3000)).toEqual({ width: 2000, height: 1500 });
  });

  it("shrinks a portrait photo to a 2000 px long edge", () => {
    expect(targetSize(3024, 4032)).toEqual({ width: 1500, height: 2000 });
  });

  it("keeps a tall receipt's short edge at 1000 px", () => {
    const size = targetSize(1500, 6000);
    expect(size).toEqual({ width: MIN_SHORT_EDGE, height: 4000 });
  });

  it("never upscales", () => {
    expect(targetSize(1200, 900)).toEqual({ width: 1200, height: 900 });
    expect(targetSize(800, 4000)).toEqual({ width: 800, height: 4000 });
  });

  it("keeps the aspect ratio", () => {
    const { width, height } = targetSize(4624, 3472);
    expect(Math.max(width, height)).toBe(MAX_LONG_EDGE);
    expect(width / height).toBeCloseTo(4624 / 3472, 2);
  });

  it("leaves a zero size alone", () => {
    expect(targetSize(0, 0)).toEqual({ width: 0, height: 0 });
  });
});

describe("shouldCompress", () => {
  it.each(["image/jpeg", "image/webp", "image/heic", "image/heif", "IMAGE/JPEG"])(
    "compresses %s",
    (type) => {
      expect(shouldCompress({ type, name: "x" })).toBe(true);
    },
  );

  it.each(["image/png", "application/pdf", "image/gif"])("sends %s as it is", (type) => {
    expect(shouldCompress({ type, name: "x" })).toBe(false);
  });

  it("goes by the extension when the type is missing", () => {
    expect(shouldCompress({ type: "", name: "IMG_0001.HEIC" })).toBe(true);
    expect(shouldCompress({ type: "", name: "shot.png" })).toBe(false);
  });
});

describe("jpegName", () => {
  it("swaps the extension", () => {
    expect(jpegName("IMG_0001.HEIC")).toBe("IMG_0001.jpg");
    expect(jpegName("receipt.jpeg")).toBe("receipt.jpg");
  });
  it("adds one when there is none", () => {
    expect(jpegName("image")).toBe("image.jpg");
    expect(jpegName("")).toBe("scan.jpg");
  });
});
