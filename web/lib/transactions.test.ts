import { describe, expect, it } from "vitest";

import {
  CARD_PAYMENTS_HREF,
  DEFAULT_FILTERS,
  DOUBLE_COUNTS_HREF,
  TRANSACTIONS_HREF,
  UNTYPED_HREF,
  backHref,
  detailHref,
  filtersFromParams,
  filtersToParams,
  formatAmount,
  isFiltered,
  listPath,
  pageCount,
  parseTxnDetail,
  parseTxnPage,
  rowName,
  statusLabel,
  typeHasCategory,
  withFilter,
  withSort,
  withoutBehind,
} from "@/lib/transactions";

const ROW = {
  id: "t1",
  statement_id: "s1",
  account_id: "a1",
  account: "Emirates NBD credit card ••4821",
  date: "2026-12-03",
  merchant: "Carrefour",
  description: "POS CARREFOUR MOE DUBAI",
  amount: "120.50",
  direction: "debit",
  currency: "AED",
  amount_aed: "120.50",
  txn_type: "purchase",
  txn_type_source: "rule",
  spend_status: "spend",
  excluded_reason: null,
  category_id: "c1",
  category: "Groceries",
  match: "statement_only",
};

describe("filters", () => {
  it("reads the URL, dropping what isn't valid", () => {
    const filters = filtersFromParams(
      new URLSearchParams(
        "account=a1&from=2026-12-01&to=bad&status=income&match=lost&q=noon&page=3",
      ),
    );
    expect(filters).toEqual({
      ...DEFAULT_FILTERS,
      accountId: "a1",
      dateFrom: "2026-12-01",
      spendStatus: "income",
      q: "noon",
      page: 3,
    });
  });

  it("writes a clean URL and the API path", () => {
    const filters = { ...DEFAULT_FILTERS, categoryId: "c1", match: "linked", q: " noon ", page: 2 };
    expect(filtersToParams(filters).toString()).toBe("category=c1&match=linked&q=noon&page=2");
    expect(filtersToParams(DEFAULT_FILTERS).toString()).toBe("");
    expect(listPath(filters)).toBe(
      "/transactions?category_id=c1&match=linked&q=noon&limit=50&offset=50",
    );
  });

  it("knows when the list is narrowed, and a filter change goes back to page 1", () => {
    expect(isFiltered(DEFAULT_FILTERS)).toBe(false);
    expect(isFiltered({ ...DEFAULT_FILTERS, q: "  " })).toBe(false);
    expect(isFiltered({ ...DEFAULT_FILTERS, spendStatus: "refund" })).toBe(true);
    expect(withFilter({ ...DEFAULT_FILTERS, page: 4 }, { accountId: "a2" }).page).toBe(1);
    expect(pageCount(0)).toBe(1);
    expect(pageCount(101)).toBe(3);
  });

  it("links to the detail and back to the same list", () => {
    expect(detailHref("t1", "")).toBe(`${TRANSACTIONS_HREF}/t1`);
    const href = detailHref("t1", "match=linked&page=2");
    expect(href).toBe(`${TRANSACTIONS_HREF}/t1?from=match%3Dlinked%26page%3D2`);
    const from = new URL(href, "http://x").searchParams.get("from");
    expect(backHref(from)).toBe(`${TRANSACTIONS_HREF}?match=linked&page=2`);
    expect(backHref(null)).toBe(TRANSACTIONS_HREF);
    // Only the list's own filters come back.
    expect(backHref("next=//evil.example&q=noon")).toBe(`${TRANSACTIONS_HREF}?q=noon`);
  });
});

describe("sorting on the server (S-34.13)", () => {
  it("keeps the sort in the URL and sends it to the API, from page 1", () => {
    const sorted = withSort({ ...DEFAULT_FILTERS, page: 3 }, "amount");
    expect(sorted).toMatchObject({ sort: { key: "amount", order: "asc" }, page: 1 });
    expect(filtersToParams(sorted).toString()).toBe("sort=amount&order=asc");
    expect(listPath(withSort(sorted, "amount"))).toContain("sort=amount&order=desc");
    expect(withSort(withSort(sorted, "amount"), "amount").sort).toBeNull();
    expect(listPath(DEFAULT_FILTERS)).not.toContain("sort=");
    expect(filtersFromParams(new URLSearchParams("sort=amount&order=desc")).sort).toEqual({
      key: "amount",
      order: "desc",
    });
    expect(filtersFromParams(new URLSearchParams("sort=balance")).sort).toBeNull();
    expect(isFiltered(sorted)).toBe(false);
  });
});

describe("the Overview row behind the list (S-34.9)", () => {
  const url = "behind=category%3Anone&from=2026-01-01&to=2026-12-31&country=ae&no-merchant=m1";

  it("round-trips the row, the Overview's country and exclusions, and back keeps them", () => {
    const filters = filtersFromParams(new URLSearchParams(url));
    expect(filters).toMatchObject({
      behind: "category:none",
      dateFrom: "2026-01-01",
      country: "AE",
      excludeMerchants: ["m1"],
    });
    expect(filtersFromParams(filtersToParams(filters))).toEqual(filters);
    expect(isFiltered(filters)).toBe(true);
    const back = backHref(filtersToParams(filters).toString());
    expect(filtersFromParams(new URL(back, "http://x").searchParams)).toEqual(filters);
  });

  it("sends them to the API", () => {
    const params = new URL(listPath(filtersFromParams(new URLSearchParams(url))), "http://x")
      .searchParams;
    expect(params.get("behind")).toBe("category:none");
    expect(params.get("country")).toBe("AE");
    expect(params.getAll("exclude_merchant")).toEqual(["m1"]);
  });

  it("drops the country and exclusions without a row, and when the chip is cleared", () => {
    const plain = filtersFromParams(new URLSearchParams("country=AE&no-merchant=m1"));
    expect(plain).toEqual(DEFAULT_FILTERS);
    const cleared = withoutBehind(filtersFromParams(new URLSearchParams(url)));
    expect(cleared).toMatchObject({ behind: "", country: "", excludeMerchants: [] });
  });

  it("reads the row's name", () => {
    expect(parseTxnPage({ items: [], behind_name: "Groceries" }).behindName).toBe("Groceries");
  });
});

describe("parsing", () => {
  it("reads a page and drops rows that don't fit", () => {
    const page = parseTxnPage({ items: [ROW, { id: "x" }, null], total: 7 });
    expect(page.total).toBe(7);
    expect(page.items).toHaveLength(1);
    expect(page.items[0]).toMatchObject({
      id: "t1",
      txnType: "purchase",
      spendStatus: "spend",
      match: "statement_only",
      category: "Groceries",
    });
    expect(
      parseTxnPage({ items: [{ ...ROW, txn_type: "spaceship", match: "?" }] }).items[0],
    ).toMatchObject({ txnType: null, match: null });
  });

  it("reads the detail with its links, pair, payee and rule", () => {
    const detail = parseTxnDetail({
      ...ROW,
      txn_type: "own_transfer",
      can_have_category: false,
      has_merchant: true,
      upi_vpa: "rahul@okhdfc",
      payments: {
        links: [
          {
            id: "l1",
            status: "auto",
            allocated_amount: "120.50",
            invoice: { id: "i1", merchant: "Carrefour", date: "2026-12-03" },
          },
        ],
        suggestions: [{ id: "bad" }],
      },
      pair: {
        kind: "own_transfer",
        cost_aed: null,
        other: { id: "t2", account: "ADCB ••1001", amount: "120.50", direction: "credit" },
      },
      payee: { id: "p1", name: "Rahul", kind: "family", counts_as_spend: true },
      rule: { id: "r1", name: "Carrefour", txn_type: null, category_id: "c2", category: "Home" },
    });
    expect(detail).not.toBeNull();
    expect(detail?.canHaveCategory).toBe(false);
    expect(detail?.links).toEqual([
      expect.objectContaining({ id: "l1", invoiceId: "i1", allocated: "120.50" }),
    ]);
    expect(detail?.suggestions).toEqual([]);
    expect(detail?.pair?.other).toMatchObject({ id: "t2", direction: "credit" });
    expect(detail?.payee).toEqual({ id: "p1", name: "Rahul", kind: "family", countsAsSpend: true });
    expect(detail?.rule).toMatchObject({ categoryId: "c2", txnType: null });
    expect(parseTxnDetail({ id: "t1" })).toBeNull();
    expect(parseTxnDetail({ ...ROW, pair: {}, payee: {}, rule: {} })).toMatchObject({
      pair: null,
      payee: null,
      rule: null,
    });
  });
});

describe("words", () => {
  it("shows AED first and money in with a plus", () => {
    expect(
      formatAmount({ amount: "120.5", currency: "AED", amountAed: "120.5", direction: "debit" }),
    ).toBe("AED 120.50");
    expect(
      formatAmount({ amount: "4799", currency: "INR", amountAed: "210.45", direction: "credit" }),
    ).toBe("+AED 210.45 · ₹4,799");
    expect(
      formatAmount({ amount: "4799", currency: "INR", amountAed: null, direction: "debit" }),
    ).toBe("₹4,799");
  });

  it("says how a row counts", () => {
    expect(statusLabel({ spendStatus: "spend", excludedReason: null })).toBe("Spending");
    expect(statusLabel({ spendStatus: "excluded", excludedReason: "card_payment" })).toBe(
      "Not counted: card bill payment",
    );
    expect(statusLabel({ spendStatus: "excluded", excludedReason: "new" })).toBe("Not counted");
    expect(statusLabel({ spendStatus: null, excludedReason: null })).toBe("Not worked out yet");
    expect(rowName({ merchant: null, description: "ATM 123" })).toBe("ATM 123");
    expect(rowName({ merchant: null, description: null })).toBe("No description");
  });

  it("knows which types have a category, as the API does", () => {
    expect(typeHasCategory("purchase", "debit")).toBe(true);
    expect(typeHasCategory("sent_to_others", "debit")).toBe(true);
    expect(typeHasCategory("interest", "debit")).toBe(true);
    expect(typeHasCategory("interest", "credit")).toBe(false);
    expect(typeHasCategory("own_transfer", "debit")).toBe(false);
    expect(typeHasCategory("salary", "credit")).toBe(false);
    expect(typeHasCategory(null, "debit")).toBe(false);
  });
});

describe("double counts", () => {
  it("opens the list on the charges with a suggested invoice", () => {
    const [path, query] = DOUBLE_COUNTS_HREF.split("?");
    expect(path).toBe(TRANSACTIONS_HREF);
    expect(filtersFromParams(new URLSearchParams(query)).match).toBe("suggested");
  });
});

describe("waiting rows (S-36.5)", () => {
  it("opens the list on the purchases asked about, or the rows not typed yet", () => {
    const [path, query] = CARD_PAYMENTS_HREF.split("?");
    expect(path).toBe(TRANSACTIONS_HREF);
    const filters = filtersFromParams(new URLSearchParams(query));
    expect(filters.waiting).toBe("card_payment");
    expect(isFiltered(filters)).toBe(true);
    expect(listPath(filters)).toContain("waiting=card_payment");
    expect(filtersToParams(filters).get("waiting")).toBe("card_payment");
    const untyped = filtersFromParams(new URLSearchParams(UNTYPED_HREF.split("?")[1]));
    expect(untyped.waiting).toBe("type");
    expect(filtersFromParams(new URLSearchParams("waiting=anything")).waiting).toBe("");
  });

  it("reads the card payment question", () => {
    const detail = parseTxnDetail({
      ...ROW,
      card_payment_question: {
        kind: "card_payment",
        debit: true,
        other: {
          id: "t9",
          account: "ENBD credit card ••4821",
          amount: "500.00",
          direction: "credit",
        },
      },
    });
    expect(detail?.cardPaymentQuestion).toEqual({
      kind: "card_payment",
      debit: true,
      other: {
        id: "t9",
        date: null,
        account: "ENBD credit card ••4821",
        amount: "500.00",
        currency: null,
        direction: "credit",
      },
    });
    expect(parseTxnDetail({ ...ROW, card_payment_question: {} })?.cardPaymentQuestion).toBeNull();
    expect(parseTxnDetail(ROW)?.cardPaymentQuestion).toBeNull();
  });
});
