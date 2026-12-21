import { describe, expect, it } from "vitest";

import {
  contractLabel,
  estimateNote,
  frequencyLabel,
  hasNoSpend,
  localToday,
  longMonth,
  parseProductPrices,
  parseRecurring,
  perPeriod,
  periodLabel,
  perUnit,
  priceExtremes,
  productHref,
  productPricesPath,
  purchasesLabel,
  quantityLabel,
  renewalLabel,
  storeLabel,
  subscriptionHref,
  subscriptionAmount,
  subscriptionDetails,
  subscriptionsNote,
  unitWord,
  vsCheapestLabel,
  type Subscription,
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
      subscriptions: { items: [], monthlyTotal: { aed: "0.00", display: null }, counted: 0 },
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

// --- Subscriptions (S-21.3) ---

const SUBSCRIPTION = {
  key: "m1:icloud+",
  name: "iCloud+",
  merchant: "Apple",
  plan: "200 GB",
  period: "monthly",
  period_source: "invoice",
  amount: { aed: "11.54", display: null },
  original_amount: "11.54",
  original_currency: "AED",
  charges: 12,
  first_charged_on: "2026-01-09",
  last_charged_on: "2026-12-09",
  last_invoice_id: "inv-1",
  next_renewal_on: "2027-01-09",
  renewal_source: "invoice",
  active: true,
  monthly: { aed: "11.54", display: null },
};

function oneSubscription(overrides: Record<string, unknown> = {}): Subscription {
  const parsed = parseRecurring({
    subscriptions: {
      items: [{ ...SUBSCRIPTION, ...overrides }],
      monthly_total: { aed: "11.54", display: null },
      counted: 1,
    },
  });
  return parsed.subscriptions.items[0];
}

describe("subscriptions", () => {
  it("parses the list, the total and how many are counted", () => {
    const parsed = parseRecurring({
      subscriptions: {
        items: [SUBSCRIPTION],
        monthly_total: { aed: "11.54", display: "270.00" },
        counted: 1,
      },
    });
    expect(parsed.subscriptions.monthlyTotal).toEqual({ aed: "11.54", display: "270.00" });
    expect(parsed.subscriptions.counted).toBe(1);
    expect(parsed.subscriptions.items[0]).toMatchObject({
      key: "m1:icloud+",
      name: "iCloud+",
      period: "monthly",
      nextRenewalOn: "2027-01-09",
      renewalSource: "invoice",
      lastInvoiceId: "inv-1",
      active: true,
    });
  });

  it("is empty when the answer has none", () => {
    expect(parseRecurring({}).subscriptions).toEqual({
      items: [],
      monthlyTotal: { aed: "0.00", display: null },
      counted: 0,
    });
  });

  it("drops a period or source it doesn't know", () => {
    const s = oneSubscription({ period: "fortnightly", renewal_source: "guess" });
    expect(s.period).toBeNull();
    expect(s.renewalSource).toBeNull();
    expect(periodLabel(s.period)).toBe("");
    expect(perPeriod(s.period)).toBe("");
  });

  it("labels the period", () => {
    expect(periodLabel("monthly")).toBe("Monthly");
    expect(periodLabel("quarterly")).toBe("Every 3 months");
    expect(perPeriod("yearly")).toBe("a year");
    expect(perPeriod("weekly")).toBe("a week");
  });

  it("shows the merchant only when it isn't the name", () => {
    expect(subscriptionDetails(oneSubscription())).toBe("Apple · 200 GB · Monthly");
    expect(
      subscriptionDetails(oneSubscription({ name: "Netflix", merchant: "Netflix", plan: null })),
    ).toBe("Monthly");
    expect(subscriptionDetails(oneSubscription({ merchant: null, plan: null, period: null }))).toBe(
      "",
    );
  });

  it("says when it renews", () => {
    const today = "2026-12-15";
    expect(renewalLabel(oneSubscription(), today)).toBe("Renews 9 Jan 2027");
    expect(renewalLabel(oneSubscription({ renewal_source: "estimated" }), today)).toBe(
      "Expected 9 Jan 2027",
    );
    expect(renewalLabel(oneSubscription({ next_renewal_on: "2026-12-10" }), today)).toBe(
      "Was due 10 Dec 2026",
    );
    expect(renewalLabel(oneSubscription({ next_renewal_on: null }), today)).toBe(
      "Renewal date unknown",
    );
    expect(
      renewalLabel(oneSubscription({ active: false, last_charged_on: "2026-08-01" }), today),
    ).toBe("No charge since 1 Aug 2026");
  });

  it("shows AED first and the original currency next to it", () => {
    const usd = oneSubscription({
      amount: { aed: "44.03", display: "1000.00" },
      original_amount: "11.99",
      original_currency: "USD",
    });
    expect(subscriptionAmount(usd, "AED")).toBe("AED 44.03 · $11.99");
    expect(subscriptionAmount(usd, "INR")).toBe("₹1,000 · $11.99");
    expect(subscriptionAmount(oneSubscription(), "AED")).toBe("AED 11.54");
  });

  it("counts the subscriptions in the total", () => {
    expect(subscriptionsNote(1)).toBe("a month across 1 subscription");
    expect(subscriptionsNote(4)).toBe("a month across 4 subscriptions");
  });

  it("gives today's local date", () => {
    expect(localToday(new Date(2026, 0, 5, 23, 30))).toBe("2026-01-05");
  });
});

describe("subscriptions with a contract (S-21.4)", () => {
  const withContract = (overrides: Record<string, unknown> = {}) =>
    oneSubscription({ contract_id: "c1", contract_ends_on: "2027-12-14", ...overrides });

  it("reads the contract and whether it is counted", () => {
    expect(withContract({ counted: false })).toMatchObject({
      contractId: "c1",
      contractEndsOn: "2027-12-14",
      counted: false,
    });
    expect(oneSubscription()).toMatchObject({ contractId: null, counted: true });
  });

  it("says until when, and when it isn't in the total", () => {
    expect(contractLabel(withContract())).toBe("Contract until 14 Dec 2027");
    expect(contractLabel(withContract({ counted: false }))).toBe(
      "Contract until 14 Dec 2027 · not in the total",
    );
    expect(contractLabel(withContract({ contract_ends_on: null }))).toBe("Contract");
    expect(contractLabel(oneSubscription())).toBe("");
  });

  it("shows a contract with no bills yet, opening the contract", () => {
    const none = withContract({
      charges: 0,
      last_charged_on: null,
      last_invoice_id: null,
      counted: false,
    });
    expect(none.lastChargedOn).toBeNull();
    expect(renewalLabel(none, "2026-12-15")).toBe("No bills yet");
    expect(subscriptionHref(none)).toBe("/contracts/c1");
    expect(subscriptionHref(withContract())).toBe("/invoices/inv-1");
  });
});
