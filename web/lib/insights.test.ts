import { describe, expect, it } from "vitest";

import {
  CHANGES_PATH,
  DINING_PATH,
  MERCHANTS_PATH,
  TAX_PATH,
  insightsPath,
  insightsRangeFromParams,
  insightsRangeToParams,
  isComparison,
  originalLabel,
  parseDining,
  parseMerchants,
  parseTax,
  taxCsvHref,
  taxKindLabel,
  taxOriginalLabel,
  visitsLabel,
  biggestMoves,
  changeLabel,
  changeTakeaway,
  direction,
  heatLevel,
  heatTakeaway,
  noEarlierData,
  parseChanges,
  pointsLabel,
  purchasesLabel,
  signedAmount,
} from "@/lib/insights";

const TALLY = {
  spend: { aed: "286.20", display: "6504.55" },
  visits: 4,
  average: { aed: "71.55", display: "1626.14" },
};

describe("range", () => {
  it("reads only valid dates from the URL", () => {
    const range = insightsRangeFromParams(new URLSearchParams("from=2026-03-01&to=soon"));
    expect(range).toEqual({ dateFrom: "2026-03-01", dateTo: "" });
  });

  it("writes only the dates that are set", () => {
    expect(insightsRangeToParams({ dateFrom: "", dateTo: "2026-04-30" }).toString()).toBe(
      "to=2026-04-30",
    );
  });

  it("builds the API paths", () => {
    expect(insightsPath(DINING_PATH, { dateFrom: "", dateTo: "" })).toBe("/insights/dining");
    expect(insightsPath(MERCHANTS_PATH, { dateFrom: "2026-03-01", dateTo: "2026-03-31" })).toBe(
      "/insights/merchants?date_from=2026-03-01&date_to=2026-03-31",
    );
  });
});

describe("parsing", () => {
  it("reads dining, keeping amounts as strings", () => {
    const dining = parseDining({
      ...TALLY,
      date_from: "2026-01-01",
      date_to: "2026-12-15",
      display_currency: "INR",
      tips: { aed: "14.40", display: null },
      service_charges: { aed: "2.20", display: "50.00" },
      months: [
        { month: "2026-11-01", ...TALLY },
        { month: "2026-10-01", spend: { aed: "0.00", display: "0.00" }, visits: 0, average: null },
      ],
    });
    expect(dining).toMatchObject({
      dateFrom: "2026-01-01",
      displayCurrency: "INR",
      visits: 4,
      spend: { aed: "286.20", display: "6504.55" },
      tips: { aed: "14.40", display: null },
      serviceCharges: { aed: "2.20", display: "50.00" },
    });
    expect(dining.months[0]).toMatchObject({ month: "2026-11-01", visits: 4 });
    expect(dining.months[1].average).toBeNull();
  });

  it("reads merchants and platforms", () => {
    const parsed = parseMerchants({
      date_from: "2026-01-01",
      date_to: "2026-12-15",
      display_currency: "AED",
      merchants: [
        { id: "m1", name: "Lulu", country: "AE", platform: null, last_visit: null, ...TALLY },
      ],
      platforms: [
        {
          name: "Amazon",
          ...TALLY,
          countries: [
            { country: "IN", currency: "INR", original: "2500.00", ...TALLY },
            { country: "AE", currency: null, original: null, ...TALLY },
          ],
        },
      ],
    });
    expect(parsed.merchants[0]).toMatchObject({ id: "m1", name: "Lulu", lastVisit: null });
    const [amazon] = parsed.platforms;
    expect(amazon.countries.map((c) => c.country)).toEqual(["IN", "AE"]);
    expect(amazon.countries[0]).toMatchObject({ currency: "INR", original: "2500.00" });
    expect(isComparison(amazon)).toBe(true);
  });

  it("tolerates a missing body", () => {
    expect(parseDining(null)).toMatchObject({ visits: 0, average: null, months: [] });
    expect(parseMerchants(undefined)).toMatchObject({ merchants: [], platforms: [] });
  });
});

describe("display", () => {
  it("counts visits and orders", () => {
    expect(visitsLabel(1)).toBe("1 visit");
    expect(visitsLabel(3, "order")).toBe("3 orders");
  });

  it("shows the printed amount only in another currency than the shown one", () => {
    const india = {
      country: "IN",
      spend: { aed: "110.00", display: null },
      visits: 1,
      average: null,
      currency: "INR",
      original: "2500.00",
    };
    expect(originalLabel(india, "AED")).toBe("₹2,500");
    expect(originalLabel(india, "INR")).toBeNull();
    expect(originalLabel({ ...india, currency: null }, "AED")).toBeNull();
  });
});

describe("tax paid", () => {
  const amount = (original: string, aed: string) => ({ original, aed });

  it("parses groups, kinds and months", () => {
    const totals = {
      by_kind: { cgst: amount("90.00", "3.96"), sgst: amount("90.00", "3.96") },
      total: amount("180.00", "7.92"),
      invoices: 1,
    };
    const tax = parseTax({
      date_from: "2026-01-01",
      date_to: "2026-12-15",
      total_aed: "7.92",
      groups: [
        {
          ...totals,
          country: "IN",
          currency: "INR",
          kinds: ["cgst", "sgst", 3],
          months: [{ ...totals, month: "2026-12-01" }],
        },
      ],
    });
    expect(tax.totalAed).toBe("7.92");
    const [india] = tax.groups;
    expect(india.kinds).toEqual(["cgst", "sgst"]);
    expect(india.byKind.cgst).toEqual({ original: "90.00", aed: "3.96" });
    expect(india.months[0]).toMatchObject({ month: "2026-12-01", invoices: 1 });
    expect(india.months[0].total).toEqual({ original: "180.00", aed: "7.92" });
  });

  it("copes with an empty or broken body", () => {
    expect(parseTax(null)).toEqual({ dateFrom: "", dateTo: "", totalAed: "0.00", groups: [] });
  });

  it("labels each kind of tax", () => {
    expect(["cgst", "sgst", "igst", "cess", "gst", "vat", "tax"].map(taxKindLabel)).toEqual([
      "CGST",
      "SGST",
      "IGST",
      "Cess",
      "GST, not split",
      "VAT",
      "Tax",
    ]);
  });

  it("shows the printed amount only for another currency than AED", () => {
    expect(taxOriginalLabel(amount("1180.00", "51.92"), "INR")).toBe("₹1,180");
    expect(taxOriginalLabel(amount("5.00", "5.00"), "AED")).toBeNull();
    expect(taxOriginalLabel(amount("5.00", "5.00"), null)).toBeNull();
  });

  it("links the CSV with the range", () => {
    expect(TAX_PATH).toBe("/insights/tax");
    expect(taxCsvHref({ dateFrom: "", dateTo: "" })).toBe("/api/insights/tax.csv");
    expect(taxCsvHref({ dateFrom: "2026-03-01", dateTo: "" })).toBe(
      "/api/insights/tax.csv?date_from=2026-03-01",
    );
  });
});

// --- What changed (S-34.17) ---

const CHANGES = {
  date_from: "2026-12-01",
  date_to: "2026-12-31",
  before_from: "2026-10-31",
  before_to: "2026-11-30",
  display_currency: "INR",
  now: {
    spend: { aed: "220.00", display: "5000.00" },
    purchases: 4,
    average: { aed: "55.00", display: "1250.00" },
    dining: { aed: "40.00", display: "909.09" },
    dining_share: "18.2",
  },
  before: {
    spend: { aed: "160.00", display: "3636.36" },
    purchases: 3,
    average: { aed: "53.33", display: "1212.05" },
    dining: { aed: "60.00", display: "1363.64" },
    dining_share: "37.5",
  },
  change: { spend: "37.5", purchases: "33.3", average: "3.1", dining_share: "-19.3" },
  categories: [
    {
      id: "g",
      name: "Groceries",
      cash_unaccounted: false,
      now: { aed: "150.00", display: "3409.09" },
      before: { aed: "80.00", display: "1818.18" },
      change: { aed: "70.00", display: "1590.91" },
      percent: "87.5",
      invoices: 2,
      bank_rows: 0,
    },
    {
      id: null,
      name: null,
      cash_unaccounted: true,
      now: { aed: "0.00", display: "0.00" },
      before: { aed: "25.00", display: "568.18" },
      change: { aed: "-25.00", display: "-568.18" },
      percent: "-100.0",
      invoices: 0,
      bank_rows: 0,
    },
  ],
  cells: [
    {
      weekday: 5,
      part: 1,
      spend: { aed: "100.00", display: "2272.73" },
      purchases: 1,
      invoices: 1,
      bank_rows: 0,
    },
    {
      weekday: 1,
      part: 1,
      spend: { aed: "30.00", display: "681.82" },
      purchases: 1,
      invoices: 1,
      bank_rows: 0,
    },
  ],
};

describe("what changed", () => {
  it("parses the API's answer", () => {
    const changes = parseChanges(CHANGES);
    expect(insightsPath(CHANGES_PATH, { dateFrom: "2026-12-01", dateTo: "" })).toBe(
      "/insights/changes?date_from=2026-12-01",
    );
    expect(changes.beforeFrom).toBe("2026-10-31");
    expect(changes.now.purchases).toBe(4);
    expect(changes.now.diningShare).toBe("18.2");
    expect(changes.change).toEqual({
      spend: "37.5",
      purchases: "33.3",
      average: "3.1",
      diningShare: "-19.3",
    });
    expect(changes.categories[0]).toMatchObject({ id: "g", invoices: 2, bankRows: 0 });
    expect(changes.categories[1].cashUnaccounted).toBe(true);
    expect(changes.cells[0]).toMatchObject({ weekday: 5, part: 1, invoices: 1 });
    expect(parseChanges(null).categories).toEqual([]);
    expect(parseChanges({ now: {} }).now.average).toBeNull();
  });

  it("labels a change", () => {
    expect(changeLabel("37.5")).toBe("+37.5%");
    expect(changeLabel("-8.0")).toBe("-8%");
    expect(changeLabel("-100.0")).toBe("-100%");
    expect(changeLabel("99.9")).toBe("+99.9%");
    expect(changeLabel("100.0")).toBe("2×");
    expect(changeLabel("384.4")).toBe("4.8×");
    expect(changeLabel("1623.4")).toBe("17×");
    expect(changeLabel("135784.0")).toBe("1,359×");
    expect(changeLabel("0.0")).toBe("No change");
    expect(changeLabel(null)).toBe("New");
    expect(pointsLabel("-19.3")).toBe("-19.3 pts");
    expect(pointsLabel("2.0")).toBe("+2 pts");
    expect(pointsLabel("0")).toBe("No change");
    expect(pointsLabel(null)).toBeNull();
    expect([direction("1"), direction("-1"), direction("0"), direction(null)]).toEqual([
      "up",
      "down",
      "flat",
      "up",
    ]);
    expect(purchasesLabel(1)).toBe("1 purchase");
    expect(purchasesLabel(3)).toBe("3 purchases");
  });

  it("signs an amount in the shown currency", () => {
    expect(signedAmount({ aed: "70.00", display: "1590.91" }, "AED")).toBe("+AED 70.00");
    expect(signedAmount({ aed: "-20.00", display: null }, "AED")).toBe("-AED 20.00");
    expect(signedAmount({ aed: "-25.00", display: "-568.18" }, "INR")).toBe("-₹568.18");
    expect(signedAmount({ aed: "0.00", display: "0.00" }, "AED")).toBe("AED 0.00");
  });

  it("shades the heatmap against its biggest cell", () => {
    expect(heatLevel("0.00", "100.00")).toBe(0);
    expect(heatLevel("-5.00", "100.00")).toBe(0);
    expect(heatLevel("1.00", "100.00")).toBe(1);
    expect(heatLevel("50.00", "100.00")).toBe(2);
    expect(heatLevel("51.00", "100.00")).toBe(3);
    expect(heatLevel("100.00", "100.00")).toBe(4);
    expect(heatLevel("10.00", "0")).toBe(0);
  });

  it("writes one-line takeaways", () => {
    const changes = parseChanges(CHANGES);
    const moves = biggestMoves(changes.categories);
    expect([moves.up?.name, moves.down?.cashUnaccounted]).toEqual(["Groceries", true]);
    expect(changeTakeaway(changes.categories, "AED")).toBe(
      "Groceries grew most, +AED 70.00 · Cash (unaccounted) fell most, -AED 25.00",
    );
    expect(changeTakeaway([], "AED")).toBeNull();
    expect(heatTakeaway(changes.cells, "AED")).toBe("Most spent on Fridays, days 1–7: AED 100.00");
    expect(heatTakeaway([], "AED")).toBeNull();
  });
});

describe("noEarlierData", () => {
  const headline = (purchases: number, aed: string) => ({
    spend: { aed, display: aed },
    purchases,
  });
  it("is true with spending now and none before", () => {
    const changes = { now: headline(3, "120.00"), before: headline(0, "0.00") };
    expect(noEarlierData(changes as never)).toBe(true);
  });
  it("is false when there was spending before, or none at all", () => {
    expect(
      noEarlierData({ now: headline(3, "120.00"), before: headline(1, "10.00") } as never),
    ).toBe(false);
    expect(noEarlierData({ now: headline(0, "0.00"), before: headline(0, "0.00") } as never)).toBe(
      false,
    );
  });
});
