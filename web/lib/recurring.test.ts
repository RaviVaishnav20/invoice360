import { describe, expect, it } from "vitest";

import {
  estimateNote,
  frequencyLabel,
  hasNoSpend,
  longMonth,
  parseRecurring,
  purchasesLabel,
} from "@/lib/recurring";

const BODY = {
  display_currency: "INR",
  months: [
    { month: "2026-11-01", amount: { aed: "330.00", display: "7500.00" }, partial: false },
    { month: "2026-12-01", amount: { aed: "120.50", display: null }, partial: true },
  ],
  estimate: {
    month: "2027-01-01",
    amount: { aed: "315.00", display: "7159.09" },
    based_on: ["2026-09-01", "2026-10-01", "2026-11-01"],
  },
  products: [
    {
      id: "p1",
      name: "Almarai Fresh Milk",
      unit: "L",
      purchases: 31,
      avg_gap_days: "2.94",
      last_bought_on: "2026-12-15",
      monthly: { aed: "103.33", display: null },
    },
    {
      id: "p2",
      name: "Water",
      unit: null,
      purchases: 4,
      avg_gap_days: "4.00",
      last_bought_on: "2026-12-13",
      monthly: null,
    },
  ],
};

describe("parseRecurring", () => {
  it("keeps amounts as decimal strings", () => {
    const data = parseRecurring(BODY);
    expect(data.displayCurrency).toBe("INR");
    expect(data.months).toEqual([
      { month: "2026-11-01", amount: { aed: "330.00", display: "7500.00" }, partial: false },
      { month: "2026-12-01", amount: { aed: "120.50", display: null }, partial: true },
    ]);
    expect(data.estimate).toEqual({
      month: "2027-01-01",
      amount: { aed: "315.00", display: "7159.09" },
      basedOn: ["2026-09-01", "2026-10-01", "2026-11-01"],
    });
    expect(data.products[0]).toEqual({
      id: "p1",
      name: "Almarai Fresh Milk",
      unit: "L",
      purchases: 31,
      avgGapDays: 2.94,
      lastBoughtOn: "2026-12-15",
      monthly: { aed: "103.33", display: null },
    });
    expect(data.products[1].monthly).toBeNull();
  });

  it("copes with no estimate and a bad body", () => {
    expect(parseRecurring({ ...BODY, estimate: null }).estimate).toBeNull();
    expect(parseRecurring(null)).toEqual({
      displayCurrency: "AED",
      months: [],
      estimate: null,
      products: [],
    });
  });
});

describe("labels", () => {
  it.each([
    [1, "Daily"],
    [2.94, "Every 3 days"],
    [7.2, "Every 7 days"],
    [10, "Weekly"],
    [14, "Every 2 weeks"],
    [30.5, "Monthly"],
    [91, "Every 3 months"],
    [0, ""],
  ])("%s days apart reads %s", (gap, label) => {
    expect(frequencyLabel(gap)).toBe(label);
  });

  it("counts purchases", () => {
    expect(purchasesLabel(1)).toBe("Bought 1 time");
    expect(purchasesLabel(31)).toBe("Bought 31 times");
  });

  it("says what the estimate averages", () => {
    expect(estimateNote(["2026-09-01", "2026-10-01", "2026-11-01"])).toBe(
      "Average of the last 3 full months",
    );
    expect(estimateNote(["2026-11-01"])).toBe("Last full month");
    expect(estimateNote([])).toBe("");
  });

  it("names a month in full", () => {
    expect(longMonth("2027-01-01")).toBe("January 2027");
    expect(longMonth("bad")).toBe("bad");
  });

  it("knows when there's nothing to chart", () => {
    expect(hasNoSpend(parseRecurring(BODY).months)).toBe(false);
    expect(
      hasNoSpend([{ month: "2026-12-01", amount: { aed: "0.00", display: null }, partial: true }]),
    ).toBe(true);
  });
});
