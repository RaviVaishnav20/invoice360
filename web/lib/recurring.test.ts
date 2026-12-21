import { describe, expect, it } from "vitest";

import {
  estimateNote,
  frequencyLabel,
  hasNoSpend,
  longMonth,
  parseProductPrices,
  parseRecurring,
  perUnit,
  priceExtremes,
  productHref,
  productPricesPath,
  purchasesLabel,
  quantityLabel,
  storeLabel,
  unitWord,
  vsCheapestLabel,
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

// --- A product's prices (S-21.2) ---

const PRICES = {
  id: "p1",
  name: "Almarai Fresh Milk",
  unit: "L",
  display_currency: "AED",
  points: [
    {
      date: "2026-11-01",
      invoice_id: "i1",
      merchant: "Spinneys",
      quantity: "2.000",
      paid: { aed: "13.00", display: "13.00" },
      unit_price: { aed: "6.50", display: "6.50" },
    },
    {
      date: "2026-11-05",
      invoice_id: "i2",
      merchant: null,
      quantity: "4",
      paid: { aed: "22.00", display: "22.00" },
      unit_price: { aed: "5.50", display: "5.50" },
    },
    {
      date: "2026-11-09",
      invoice_id: "i3",
      merchant: "Lulu",
      quantity: "2",
      paid: { aed: "12.00", display: "12.00" },
      unit_price: { aed: "6.00", display: "6.00" },
    },
  ],
  stores: [
    {
      merchant_id: "m1",
      merchant: "Lulu",
      unit_price: { aed: "5.60", display: null },
      purchases: 2,
      vs_cheapest_pct: "0.0",
    },
    {
      merchant_id: null,
      merchant: null,
      unit_price: { aed: "6.00", display: null },
      purchases: 1,
      vs_cheapest_pct: "7.1",
    },
  ],
  stores_since: "2026-09-17",
};

describe("parseProductPrices", () => {
  it("keeps amounts as strings and maps the fields", () => {
    const parsed = parseProductPrices(PRICES);
    expect(parsed.unit).toBe("L");
    expect(parsed.points[0]).toEqual({
      date: "2026-11-01",
      invoiceId: "i1",
      merchant: "Spinneys",
      quantity: "2.000",
      paid: { aed: "13.00", display: "13.00" },
      unitPrice: { aed: "6.50", display: "6.50" },
    });
    expect(parsed.stores[1]).toEqual({
      merchantId: null,
      merchant: null,
      unitPrice: { aed: "6.00", display: null },
      purchases: 1,
      vsCheapestPct: 7.1,
    });
    expect(parsed.storesSince).toBe("2026-09-17");
  });

  it("survives an empty body", () => {
    expect(parseProductPrices(null)).toEqual({
      id: "",
      name: "",
      unit: "pcs",
      displayCurrency: "AED",
      points: [],
      stores: [],
      storesSince: "",
    });
  });
});

describe("product price labels", () => {
  it("names the unit a price is per", () => {
    expect(unitWord("L")).toBe("litre");
    expect(unitWord("kg")).toBe("kg");
    expect(unitWord("pcs")).toBe("piece");
    expect(perUnit("AED 5.60", "L")).toBe("AED 5.60 / L");
    expect(perUnit("AED 0.73", "pcs")).toBe("AED 0.73 / piece");
  });

  it("compares a store with the cheapest", () => {
    expect(vsCheapestLabel(0)).toBe("Cheapest");
    expect(vsCheapestLabel(7.1)).toBe("7.1% more");
    expect(vsCheapestLabel(25)).toBe("25% more");
  });

  it("labels quantities and stores", () => {
    expect(quantityLabel("2.000", "L")).toBe("2 L");
    expect(quantityLabel("1.250", "kg")).toBe("1.25 kg");
    expect(quantityLabel("1", "pcs")).toBe("1 piece");
    expect(quantityLabel("30", "pcs")).toBe("30 pieces");
    expect(storeLabel(null)).toBe("Unknown store");
    expect(productHref("a b")).toBe("/recurring/products/a%20b");
    expect(productPricesPath("p1")).toBe("/recurring/products/p1/prices");
  });

  it("finds the latest, lowest and highest prices", () => {
    const { points } = parseProductPrices(PRICES);
    const found = priceExtremes(points);
    expect(found?.latest.invoiceId).toBe("i3");
    expect(found?.lowest.invoiceId).toBe("i2");
    expect(found?.highest.invoiceId).toBe("i1");
    expect(priceExtremes([])).toBeNull();
  });
});
