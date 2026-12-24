import { describe, expect, it } from "vitest";

import {
  DEFAULT_FILTERS,
  DOUBLE_COUNTS_HREF,
  TRANSACTIONS_HREF,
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
