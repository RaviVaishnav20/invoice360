import { describe, expect, it } from "vitest";

import {
  UNCATEGORISED,
  boughtQuantity,
  categoryKey,
  categoryLabel,
  categoryRows,
  contractLabel,
  frequencyLabel,
  itemsLabel,
  localToday,
  monthlySpend,
  pricePer,
  productsIn,
  rhythmLabel,
  selectedCategory,
  shareLabel,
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

const A = (aed: string, display: string | null = aed) => ({ aed, display });
const MONTHS = ["2026-07-01", "2026-08-01", "2026-09-01", "2026-10-01", "2026-11-01", "2026-12-01"];
const zero = (n: number) => Array.from({ length: n }, () => A("0.00"));

const BODY = {
  display_currency: "AED",
  months: MONTHS,
  headline: { this_month: A("56.00"), average_month: A("56.00"), share: "15.0" },
  categories: [
    { id: "g", parent_id: null, name: "Groceries", total: A("168.00"), items: "12", months: [...zero(3), A("56.00"), A("56.00"), A("56.00")] },
    { id: null, parent_id: null, name: null, total: A("15.00"), items: "3", months: [...zero(3), A("5.00"), A("5.00"), A("5.00")] },
    { id: "d", parent_id: "g", name: "Dairy", total: A("30.00"), items: "6", months: [...zero(3), A("10.00"), A("10.00"), A("10.00")] },
    { id: "g", parent_id: "g", name: "Groceries", total: A("120.00"), items: "3", months: [...zero(3), A("40.00"), A("40.00"), A("40.00")] },
    { id: "p", parent_id: "g", name: "Produce", total: A("18.00"), items: "3", months: [...zero(3), A("6.00"), A("6.00"), A("6.00")] },
  ],
  products: [
    { id: "rice", name: "Rice", category_id: "g", top_category_id: "g", purchases: 3, quantity: "3", price_unit: null, spent: A("120.00"), average_price: A("40.00"), last_bought_on: "2026-12-03", avg_gap_days: null, next_due_on: null },
    { id: "milk", name: "Milk", category_id: "d", top_category_id: "g", purchases: 7, quantity: "6", price_unit: null, spent: A("30.00"), average_price: A("5.00"), last_bought_on: "2026-12-13", avg_gap_days: "7.00", next_due_on: "2026-12-20" },
    { id: "tomato", name: "Tomato", category_id: "p", top_category_id: "g", purchases: 3, quantity: "2.5", price_unit: "kg", spent: A("18.00"), average_price: A("7.20"), last_bought_on: "2026-12-03", avg_gap_days: null, next_due_on: null },
    { id: "soap", name: "Soap", category_id: null, top_category_id: null, purchases: 3, quantity: "3", price_unit: null, spent: A("15.00"), average_price: null, last_bought_on: "2026-12-03", avg_gap_days: null, next_due_on: null },
  ],
}; // prettier-ignore

describe("parseRecurring", () => {
  it("keeps amounts as decimal strings", () => {
    const data = parseRecurring(BODY);
    expect(data.months).toEqual(MONTHS);
    expect(data.headline).toEqual({
      thisMonth: A("56.00"),
      averageMonth: A("56.00"),
      share: "15.0",
    });
    expect(data.categories[1]).toEqual({
      id: null,
      parentId: null,
      name: null,
      total: A("15.00"),
      items: "3",
      months: [...zero(3), A("5.00"), A("5.00"), A("5.00")],
    });
    expect(data.products[1]).toEqual({
      id: "milk",
      name: "Milk",
      categoryId: "d",
      topCategoryId: "g",
      purchases: 7,
      quantity: "6",
      priceUnit: null,
      spent: A("30.00"),
      averagePrice: A("5.00"),
      lastBoughtOn: "2026-12-13",
      avgGapDays: 7,
      nextDueOn: "2026-12-20",
    });
    expect(data.products[3].averagePrice).toBeNull();
  });

  it("copes with a bad body", () => {
    expect(parseRecurring(null)).toEqual({
      displayCurrency: "AED",
      months: [],
      headline: { thisMonth: { aed: "0.00", display: null }, averageMonth: null, share: null },
      categories: [],
      products: [],
      subscriptions: { items: [], monthlyTotal: { aed: "0.00", display: null }, counted: 0 },
    });
  });
});

describe("the category filter", () => {
  const data = parseRecurring(BODY);
  const ids = (rows: { id: string | null }[]) => rows.map((r) => r.id);

  it("lists top-level categories, then a category's sub-categories", () => {
    expect(ids(categoryRows(data.categories, null))).toEqual(["g", null]);
    expect(ids(categoryRows(data.categories, "g"))).toEqual(["d", "g", "p"]);
    expect(categoryRows(data.categories, "d")).toEqual([]);
    expect(categoryRows(data.categories, UNCATEGORISED)).toEqual([]);
  });

  it("picks the chosen row", () => {
    expect(selectedCategory(data.categories, "g")?.total.aed).toBe("168.00");
    expect(selectedCategory(data.categories, "d")?.name).toBe("Dairy");
    expect(selectedCategory(data.categories, UNCATEGORISED)?.total.aed).toBe("15.00");
    expect(selectedCategory(data.categories, null)).toBeNull();
    expect(selectedCategory(data.categories, "gone")).toBeNull();
    expect(categoryKey({ id: null })).toBe(UNCATEGORISED);
    expect(categoryLabel(null)).toBe("Uncategorised");
  });

  it("sums the months under the filter", () => {
    expect(monthlySpend(data, null).map((m) => m.aed)).toEqual([
      "0.00", "0.00", "0.00", "61.00", "61.00", "61.00",
    ]); // prettier-ignore
    expect(monthlySpend(data, "d").at(-1)).toEqual(A("10.00"));
    expect(monthlySpend({ ...data, categories: [{ ...data.categories[0], months: [A("1.00", null)] }] }, null)).toEqual([
      A("1.00", null), A("0.00"), A("0.00"), A("0.00"), A("0.00"), A("0.00"),
    ]); // prettier-ignore
  });

  it("filters the products", () => {
    expect(productsIn(data.products, null)).toHaveLength(4);
    expect(productsIn(data.products, "g").map((p) => p.id)).toEqual(["rice", "milk", "tomato"]);
    expect(productsIn(data.products, "d").map((p) => p.id)).toEqual(["milk"]);
    expect(productsIn(data.products, UNCATEGORISED).map((p) => p.id)).toEqual(["soap"]);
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

  it("names a month in full", () => {
    expect(longMonth("2027-01-01")).toBe("January 2027");
    expect(longMonth("bad")).toBe("bad");
  });

  it("says the share, the quantity and what a price is per", () => {
    expect(shareLabel("15.0")).toBe("15% of all spending");
    expect(shareLabel("7.25")).toBe("7.3% of all spending");
    expect(shareLabel(null)).toBe("No spending yet");
    expect(boughtQuantity({ quantity: "2.500", priceUnit: "kg" })).toBe("2.5 kg");
    expect(boughtQuantity({ quantity: "6", priceUnit: null })).toBe("6");
    expect(itemsLabel("1")).toBe("1 item");
    expect(itemsLabel("12")).toBe("12 items");
    expect(pricePer("kg")).toBe("/ kg");
    expect(pricePer(null)).toBe("each");
  });

  it("gives a rhythm only when the gaps are steady", () => {
    expect(rhythmLabel({ avgGapDays: 7, nextDueOn: "2026-12-20" })).toBe(
      "Every 7 days · next 20 Dec 2026",
    );
    expect(rhythmLabel({ avgGapDays: null, nextDueOn: null })).toBe("");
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
