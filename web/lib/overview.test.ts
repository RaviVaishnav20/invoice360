import { describe, expect, it } from "vitest";

import {
  DEFAULT_OVERVIEW_FILTERS,
  categoryKey,
  categoryName,
  categoryTree,
  exclusionSummary,
  hasExclusions,
  overviewOptionsPath,
  parseOverviewOptions,
  withDescendants,
  chartValue,
  countryLabel,
  merchantLabel,
  monthLabel,
  trendTitle,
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
  alerts: {
    needs_review: 1,
    possible_duplicates: 2,
    not_converted: 3,
    possible_double_counts: 4,
    possible_card_payments: 5,
    untyped: 6,
  },
};

describe("overview filters", () => {
  it("reads only valid values from the URL", () => {
    const params = new URLSearchParams("from=2026-01-01&to=bad&country=in&category=abc");
    expect(overviewFiltersFromParams(params)).toEqual({
      dateFrom: "2026-01-01",
      dateTo: "",
      country: "IN",
      categoryId: "abc",
      excludeTransfers: false,
      excludeAccounts: [],
      excludeCategories: [],
      excludeMerchants: [],
    });
    expect(overviewFiltersFromParams(new URLSearchParams())).toEqual(DEFAULT_OVERVIEW_FILTERS);
  });

  it("writes only the set filters, and builds the API path", () => {
    const filters = { ...DEFAULT_OVERVIEW_FILTERS, dateTo: "2026-06-30", categoryId: "c1" };
    expect(overviewFiltersToParams(filters).toString()).toBe("to=2026-06-30&category=c1");
    expect(overviewPath(filters)).toBe("/overview?date_to=2026-06-30&category_id=c1");
    expect(overviewPath(DEFAULT_OVERVIEW_FILTERS)).toBe("/overview");
  });

  it("keeps what is left out in the URL and sends it to the API (S-34.4)", () => {
    const params = new URLSearchParams(
      "no-transfers=1&no-account=a1&no-account=cash&no-account=a1&no-category=c1&no-merchant=name%3AEmarat&no-merchant=",
    );
    const filters = overviewFiltersFromParams(params);
    expect(filters.excludeTransfers).toBe(true);
    expect(filters.excludeAccounts).toEqual(["a1", "cash"]);
    expect(filters.excludeCategories).toEqual(["c1"]);
    expect(filters.excludeMerchants).toEqual(["name:Emarat"]);
    expect(hasExclusions(filters)).toBe(true);
    expect(hasExclusions(DEFAULT_OVERVIEW_FILTERS)).toBe(false);

    // A round trip gives the same filters back.
    expect(overviewFiltersFromParams(overviewFiltersToParams(filters))).toEqual(filters);
    expect(overviewPath(filters)).toBe(
      "/overview?exclude_transfers=true&exclude_account=a1&exclude_account=cash" +
        "&exclude_category=c1&exclude_merchant=name%3AEmarat",
    );
    // Options are for the range and country only, never the exclusions.
    expect(overviewOptionsPath({ ...filters, dateFrom: "2026-01-01" })).toBe(
      "/overview/options?date_from=2026-01-01",
    );
    expect(
      overviewFiltersFromParams(new URLSearchParams("no-transfers=yes")).excludeTransfers,
    ).toBe(false);
  });

  it("summarises what is left out", () => {
    expect(
      exclusionSummary({
        excludeTransfers: true,
        excludeAccounts: ["a"],
        excludeCategories: ["c1", "c2"],
        excludeMerchants: [],
      }),
    ).toEqual(["Transfers left out", "1 account left out", "2 categories left out"]);
  });
});

describe("filter options", () => {
  const categories = [
    { id: "g", parentId: null, name: "Groceries" },
    { id: "d", parentId: "g", name: "Dairy" },
    { id: "m", parentId: "d", name: "Milk" },
    { id: "e", parentId: null, name: "Electronics" },
    { id: "o", parentId: "gone", name: "Orphan" },
  ];

  it("orders categories as a tree, children after their parent", () => {
    expect(categoryTree(categories)).toEqual([
      { id: "g", name: "Groceries", depth: 0 },
      { id: "d", name: "Dairy", depth: 1 },
      { id: "m", name: "Milk", depth: 2 },
      { id: "e", name: "Electronics", depth: 0 },
      { id: "o", name: "Orphan", depth: 0 },
    ]);
    expect(withDescendants("g", categories)).toEqual(["g", "d", "m"]);
    expect(withDescendants("e", categories)).toEqual(["e"]);
  });

  it("parses the options; no accounts while viewing as a user", () => {
    const body = {
      categories: [{ id: "g", parent_id: null, name: "Groceries" }],
      merchants: [{ key: "name:Emarat", name: "Emarat", country: null, amount: { aed: "40.00" } }],
      accounts: [{ key: "cash", name: "Cash", account_type: null }],
    };
    const options = parseOverviewOptions(body);
    expect(options.categories).toEqual([{ id: "g", parentId: null, name: "Groceries" }]);
    expect(options.merchants[0]).toEqual({
      key: "name:Emarat",
      name: "Emarat",
      country: null,
      amount: { aed: "40.00", display: null },
    });
    expect(options.accounts).toEqual([{ key: "cash", name: "Cash", accountType: null }]);
    expect(parseOverviewOptions({ ...body, accounts: null }).accounts).toBeNull();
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
      invoices: 0,
      bankRows: 0,
    });
    expect(data.merchants[0].amount).toEqual({ aed: "140.00", display: null });
    expect(data.recent[0].grandTotalDisplay).toBe("113.00");
    expect(data.recent[0].invoiceId).toBe("i");
    expect(data.alerts).toEqual({
      needsReview: 1,
      possibleDuplicates: 2,
      notConverted: 3,
      possibleDoubleCounts: 4,
      possibleCardPayments: 5,
      untyped: 6,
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

describe("trendTitle", () => {
  it("names the month the trend ends on, as it follows the range", () => {
    const trend = Array.from({ length: 12 }, (_, i) => ({
      month: `2025-${String(i + 1).padStart(2, "0")}-01`,
    }));
    expect(trendTitle(trend)).toBe("12 months to Dec 2025");
  });
  it("falls back when there is no trend", () => {
    expect(trendTitle([])).toBe("Monthly spend");
  });
});
