import { describe, expect, it } from "vitest";

import {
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
