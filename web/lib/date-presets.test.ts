import { describe, expect, it } from "vitest";

import { activeCount, activePreset, presetRange } from "./date-presets";

const day = (y: number, m: number, d: number) => new Date(y, m - 1, d, 12);

describe("presetRange", () => {
  it("gives whole months and years", () => {
    const today = day(2027, 3, 15);
    expect(presetRange("this-month", today)).toEqual({
      dateFrom: "2027-03-01",
      dateTo: "2027-03-31",
    });
    expect(presetRange("last-month", today)).toEqual({
      dateFrom: "2027-02-01",
      dateTo: "2027-02-28",
    });
    expect(presetRange("this-year", today)).toEqual({
      dateFrom: "2027-01-01",
      dateTo: "2027-12-31",
    });
  });

  it("steps back over a year's start, and keeps a leap day", () => {
    expect(presetRange("last-month", day(2027, 1, 1))).toEqual({
      dateFrom: "2026-12-01",
      dateTo: "2026-12-31",
    });
    expect(presetRange("this-month", day(2028, 2, 29)).dateTo).toBe("2028-02-29");
    expect(presetRange("this-month", day(2027, 12, 31))).toEqual({
      dateFrom: "2027-12-01",
      dateTo: "2027-12-31",
    });
  });

  it("makes the last 12 months the pages' default, an empty range", () => {
    expect(presetRange("last-12-months", day(2027, 3, 15))).toEqual({ dateFrom: "", dateTo: "" });
  });
});

describe("activePreset", () => {
  it("knows the preset a range is", () => {
    const today = day(2027, 3, 15);
    expect(activePreset({ dateFrom: "", dateTo: "" }, today)).toBe("last-12-months");
    expect(activePreset({ dateFrom: "2027-02-01", dateTo: "2027-02-28" }, today)).toBe(
      "last-month",
    );
    expect(activePreset({ dateFrom: "2027-02-01", dateTo: "2027-02-27" }, today)).toBeNull();
  });
});

describe("activeCount", () => {
  it("counts the filters that are on", () => {
    expect(activeCount(["", "  ", null, undefined, false])).toBe(0);
    expect(activeCount(["AE", "", true, "2027-01-01"])).toBe(3);
  });
});
