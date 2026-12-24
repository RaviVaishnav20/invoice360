import { describe, expect, it } from "vitest";

import {
  DEFAULT_OVERVIEW_FILTERS,
  categoryKey,
  categoryName,
  chartValue,
  countryLabel,
  merchantLabel,
  monthLabel,
  overviewFiltersFromParams,
  overviewFiltersToParams,
  overviewPath,
  parseOverview,
  shownAmount,
} from "@/lib/overview";

const BODY = {
  date_from: "2026-01-01",
  date_to: "2026-12-15",
  display_currency: "INR",
  cards: {
    this_month: { aed: "145.00", display: "3300.50" },
    year_to_date: { aed: "389.00", display: null },
    in_range: { aed: "389.00", display: "8850.00" },
    purchase_count: 5,
  },
  trend: [{ month: "2026-12-01", amount: { aed: "145.00", display: "3300.50" } }],
  categories: {
    parent: { id: "g", name: "Groceries" },
    items: [
      { id: "d", name: "Dairy", has_children: false, amount: { aed: "96.00", display: null } },
      { id: null, name: null, has_children: false, amount: { aed: "1.00", display: null } },
    ],
  },
  merchants: [{ id: "m", name: "Carrefour", country: "AE", amount: { aed: "140.00" } }],
  countries: [{ country: "AE", amount: { aed: "345.00", display: "7800.00" } }],
  recent: [
    {
      id: "i",
      kind: "invoice",
      invoice_id: "i",
      date: "2026-12-10",
      merchant: null,
      currency: "AED",
      grand_total: "5.00",
      grand_total_aed: "5.00",
      grand_total_display: "113.00",
    },
  ],
  alerts: { needs_review: 1, possible_duplicates: 2, not_converted: 3, possible_double_counts: 4 },
};

describe("overview filters", () => {
  it("reads only valid values from the URL", () => {
    const params = new URLSearchParams("from=2026-01-01&to=bad&country=in&category=abc");
    expect(overviewFiltersFromParams(params)).toEqual({
      dateFrom: "2026-01-01",
      dateTo: "",
      country: "IN",
      categoryId: "abc",
    });
    expect(overviewFiltersFromParams(new URLSearchParams())).toEqual(DEFAULT_OVERVIEW_FILTERS);
  });

  it("writes only the set filters, and builds the API path", () => {
    const filters = { ...DEFAULT_OVERVIEW_FILTERS, dateTo: "2026-06-30", categoryId: "c1" };
    expect(overviewFiltersToParams(filters).toString()).toBe("to=2026-06-30&category=c1");
    expect(overviewPath(filters)).toBe("/overview?date_to=2026-06-30&category_id=c1");
    expect(overviewPath(DEFAULT_OVERVIEW_FILTERS)).toBe("/overview");
  });
});

describe("parseOverview", () => {
  it("keeps amounts as decimal strings", () => {
    const data = parseOverview(BODY);
    expect(data.displayCurrency).toBe("INR");
    expect(data.cards.thisMonth).toEqual({ aed: "145.00", display: "3300.50" });
    expect(data.cards.yearToDate.display).toBeNull();
    expect(data.cards.purchaseCount).toBe(5);
    expect(data.categories.parent).toEqual({ id: "g", name: "Groceries" });
    expect(data.categories.items[1]).toEqual({
      id: null,
      name: null,
      hasChildren: false,
      amount: { aed: "1.00", display: null },
      cashUnaccounted: false,
    });
    expect(data.merchants[0].amount).toEqual({ aed: "140.00", display: null });
    expect(data.recent[0].grandTotalDisplay).toBe("113.00");
    expect(data.recent[0].invoiceId).toBe("i");
    expect(data.alerts).toEqual({
      needsReview: 1,
      possibleDuplicates: 2,
      notConverted: 3,
      possibleDoubleCounts: 4,
    });
  });

  it("tells unaccounted cash from uncategorised spend (S-27.4)", () => {
    const data = parseOverview({
      ...BODY,
      categories: {
        parent: null,
        items: [
          {
            id: null,
            name: "Cash (unaccounted)",
            cash_unaccounted: true,
            has_children: false,
            amount: { aed: "380.00", display: null },
          },
          { id: null, name: null, has_children: false, amount: { aed: "120.00", display: null } },
        ],
      },
    });
    const [cash, other] = data.categories.items;
    expect(cash.cashUnaccounted).toBe(true);
    expect([categoryKey(cash), categoryName(cash.name, cash.cashUnaccounted)]).toEqual([
      "cash-unaccounted",
      "Cash (unaccounted)",
    ]);
    expect([categoryKey(other), categoryName(other.name, other.cashUnaccounted)]).toEqual([
      "uncategorised",
      "Uncategorised",
    ]);
  });

  it("survives an empty or odd answer", () => {
    const data = parseOverview(null);
    expect(data.trend).toEqual([]);
    expect(data.categories).toEqual({ parent: null, items: [] });
    expect(data.cards.inRange).toEqual({ aed: "0.00", display: null });
  });
});

describe("display", () => {
  it("shows the display currency when there's a rate, AED otherwise", () => {
    expect(shownAmount({ aed: "145.00", display: "3300.50" }, "INR")).toBe("₹3,300.50");
    expect(shownAmount({ aed: "145.00", display: null }, "INR")).toBe("AED 145.00");
    expect(shownAmount({ aed: "1234.5", display: "1234.5" }, "AED")).toBe("AED 1,234.50");
    expect(chartValue({ aed: "145.00", display: "3300.50" }, "INR")).toBe(3300.5);
    expect(chartValue({ aed: "145.00", display: null }, "INR")).toBe(145);
  });

  it("labels months, merchants, categories and countries", () => {
    expect(monthLabel("2026-03-01")).toBe("Mar 26");
    expect(monthLabel("2026-09-01")).toBe("Sep 26");
    expect(categoryName(null)).toBe("Uncategorised");
    expect(countryLabel("AE")).toBe("UAE");
    expect(countryLabel("FR")).toBe("France");
    expect(countryLabel(null)).toBe("Unknown");
    const all = [
      { id: "1", name: "Starbucks", country: "AE", amount: { aed: "1", display: null } },
      { id: "2", name: "Starbucks", country: "IN", amount: { aed: "1", display: null } },
      { id: "3", name: "Lulu", country: "AE", amount: { aed: "1", display: null } },
    ];
    expect(merchantLabel("Starbucks", "IN", all)).toBe("Starbucks (IN)");
    expect(merchantLabel("Lulu", "AE", all)).toBe("Lulu");
    expect(merchantLabel(null, null, all)).toBe("Unknown merchant");
  });
});

describe("recent purchases (S-29.1)", () => {
  it("tells a statement row, which has no invoice, from an invoice", () => {
    const data = parseOverview({
      ...BODY,
      recent: [
        {
          id: "t",
          kind: "statement",
          invoice_id: null,
          date: "2026-12-11",
          merchant: "Dubai Holding",
          currency: "AED",
          grand_total: "7500.00",
          grand_total_aed: "7500.00",
          grand_total_display: null,
        },
      ],
    });
    expect(data.recent[0]).toMatchObject({ id: "t", kind: "statement", invoiceId: null });
  });
});
