import { describe, expect, it } from "vitest";

import {
  DEFAULT_FILTERS,
  DUPLICATES_HREF,
  INVOICE_STATUSES,
  PAGE_SIZE,
  categoryLabel,
  filtersFromParams,
  filtersToParams,
  formatInvoiceDate,
  formatMoney,
  formatOriginal,
  formatRate,
  formatTotal,
  invoiceListPath,
  invoiceStatusLabel,
  linkNote,
  isFiltered,
  nextSort,
  pageCount,
  parseFacets,
  allSelected,
  approvable,
  approvedNotice,
  bulkDeleteQuestion,
  countLabel,
  deletedNotice,
  parseInvoicePage,
  rowTitle,
  selectedRows,
  statusChoices,
  toggled,
  sourceLabel,
  withFilter,
  withSortChoice,
  withoutBehind,
  sortChoice,
  SORT_CHOICES,
} from "./invoices";

describe("filters in the URL", () => {
  it("reads defaults from an empty query", () => {
    expect(filtersFromParams(new URLSearchParams())).toEqual(DEFAULT_FILTERS);
  });

  it("round-trips every filter", () => {
    const filters = {
      ...DEFAULT_FILTERS,
      dateFrom: "2026-01-01",
      dateTo: "2026-01-31",
      merchantId: "m1",
      country: "AE",
      category: "grocery",
      status: "needs_review",
      q: "carrefour",
      sort: "total" as const,
      order: "asc" as const,
      page: 3,
    };
    expect(filtersFromParams(filtersToParams(filters))).toEqual(filters);
  });

  it("drops invalid values", () => {
    const params = new URLSearchParams("from=yesterday&sort=secret&order=up&page=-2");
    expect(filtersFromParams(params)).toEqual(DEFAULT_FILTERS);
  });

  it("leaves defaults out of the URL", () => {
    expect(filtersToParams(DEFAULT_FILTERS).toString()).toBe("");
    expect(filtersToParams({ ...DEFAULT_FILTERS, q: "  " }).toString()).toBe("");
  });
});

describe("invoiceListPath", () => {
  it("maps filters to API parameters with offset paging", () => {
    const path = invoiceListPath({
      ...DEFAULT_FILTERS,
      dateFrom: "2026-02-01",
      merchantId: "m1",
      category: "dining",
      q: " shop ",
      page: 2,
    });
    const params = new URL(path, "http://x").searchParams;
    expect(new URL(path, "http://x").pathname).toBe("/invoices");
    expect(params.get("date_from")).toBe("2026-02-01");
    expect(params.get("merchant_id")).toBe("m1");
    expect(params.get("category")).toBe("dining");
    expect(params.get("q")).toBe("shop");
    expect(params.get("sort")).toBe("date");
    expect(params.get("order")).toBe("desc");
    expect(params.get("limit")).toBe(String(PAGE_SIZE));
    expect(params.get("offset")).toBe(String(PAGE_SIZE));
    expect(params.has("date_to")).toBe(false);
    expect(params.has("status")).toBe(false);
  });
});

describe("the Overview row behind the list (S-34.9)", () => {
  const url =
    "behind=merchant%3Aunknown&from=2026-01-01&to=2026-12-31&country=AE&no-transfers=1&no-account=a1";

  it("round-trips the row with the Overview's range, country and exclusions", () => {
    const filters = filtersFromParams(new URLSearchParams(url));
    expect(filters).toMatchObject({
      behind: "merchant:unknown",
      dateFrom: "2026-01-01",
      dateTo: "2026-12-31",
      country: "AE",
      excludeTransfers: true,
      excludeAccounts: ["a1"],
    });
    expect(filtersFromParams(filtersToParams(filters))).toEqual(filters);
    expect(isFiltered(filters)).toBe(true);
  });

  it("sends the row and the exclusions to the API", () => {
    const params = new URL(invoiceListPath(filtersFromParams(new URLSearchParams(url))), "http://x")
      .searchParams;
    expect(params.get("behind")).toBe("merchant:unknown");
    expect(params.get("date_from")).toBe("2026-01-01");
    expect(params.get("country")).toBe("AE");
    expect(params.get("exclude_transfers")).toBe("true");
    expect(params.getAll("exclude_account")).toEqual(["a1"]);
  });

  it("ignores exclusions and bad rows without a row", () => {
    const filters = filtersFromParams(new URLSearchParams("behind=planet%3Ax&no-account=a1"));
    expect(filters.behind).toBe("");
    expect(filters.excludeAccounts).toEqual([]);
  });

  it("clearing the chip drops the row and its exclusions, not the dates", () => {
    const cleared = withoutBehind({ ...filtersFromParams(new URLSearchParams(url)), page: 2 });
    expect(cleared).toMatchObject({
      behind: "",
      excludeTransfers: false,
      excludeAccounts: [],
      dateFrom: "2026-01-01",
      page: 1,
    });
  });

  it("reads the row's name and bank rows", () => {
    const page = parseInvoicePage({ items: [], behind_name: "Carrefour", bank_rows: 2 });
    expect(page.behindName).toBe("Carrefour");
    expect(page.bankRows).toBe(2);
    expect(parseInvoicePage({ items: [] }).bankRows).toBeNull();
  });
});

describe("filter changes", () => {
  it("go back to page 1", () => {
    const on3 = { ...DEFAULT_FILTERS, page: 3 };
    expect(withFilter(on3, { country: "IN" })).toMatchObject({ country: "IN", page: 1 });
  });

  it("sort a new column ascending, then reverse, then go back to the default (S-34.13)", () => {
    const first = nextSort({ ...DEFAULT_FILTERS, page: 3 }, "total");
    expect(first).toMatchObject({ sort: "total", order: "asc", page: 1 });
    const second = nextSort(first, "total");
    expect(second).toMatchObject({ sort: "total", order: "desc" });
    expect(nextSort(second, "total")).toMatchObject({ sort: "date", order: "desc" });
    expect(nextSort(second, "merchant")).toMatchObject({ sort: "merchant", order: "asc" });
    // The default is already newest first, so Date flips between oldest and newest first.
    expect(nextSort(DEFAULT_FILTERS, "date")).toMatchObject({ sort: "date", order: "asc" });
    expect(nextSort(nextSort(DEFAULT_FILTERS, "date"), "date")).toEqual(DEFAULT_FILTERS);
    // A chosen sort names both column and direction in the URL; the default leaves no trace.
    expect(filtersToParams(second).toString()).toBe("sort=total&order=desc");
    expect(filtersToParams(nextSort(DEFAULT_FILTERS, "date")).toString()).toBe(
      "sort=date&order=asc",
    );
    expect(filtersToParams(DEFAULT_FILTERS).toString()).toBe("");
  });

  it("sort from the phone's sort choices (S-35.7)", () => {
    expect(sortChoice(DEFAULT_FILTERS)).toBe("date:desc");
    const highest = withSortChoice({ ...DEFAULT_FILTERS, page: 3 }, "total:desc");
    expect(highest).toMatchObject({ sort: "total", order: "desc", page: 1 });
    expect(sortChoice(highest)).toBe("total:desc");
    expect(filtersToParams(highest).toString()).toBe("sort=total&order=desc");
    // Back to newest first leaves no trace in the URL.
    expect(filtersToParams(withSortChoice(highest, "date:desc")).toString()).toBe("");
    // A header sort the phone doesn't offer shows no choice; an unknown choice changes nothing.
    expect(sortChoice({ sort: "country", order: "asc" })).toBe("");
    expect(withSortChoice(highest, "country:asc")).toBe(highest);
    for (const choice of SORT_CHOICES) {
      expect(sortChoice(withSortChoice(DEFAULT_FILTERS, choice.value))).toBe(choice.value);
    }
  });

  it("know when the list is narrowed", () => {
    expect(isFiltered(DEFAULT_FILTERS)).toBe(false);
    expect(isFiltered({ ...DEFAULT_FILTERS, sort: "total", page: 4 })).toBe(false);
    expect(isFiltered({ ...DEFAULT_FILTERS, status: "needs_review" })).toBe(true);
  });

  it("count pages", () => {
    expect(pageCount(0)).toBe(1);
    expect(pageCount(PAGE_SIZE)).toBe(1);
    expect(pageCount(PAGE_SIZE + 1)).toBe(2);
  });
});

describe("parsing", () => {
  it("maps rows and drops ones without an id", () => {
    const page = parseInvoicePage({
      items: [
        {
          id: "i1",
          document_id: "d1",
          date: "2026-03-01",
          merchant: "Lulu",
          country: "AE",
          category: "grocery",
          currency: "AED",
          grand_total: "12.50",
          grand_total_aed: "12.50",
          grand_total_display: "275.12",
          status: "needs_review",
          source: "upload",
          invoice_no: null,
        },
        { merchant: "no id" },
      ],
      total: 7,
      needs_review_count: 2,
      display_currency: "INR",
    });
    expect(page.total).toBe(7);
    expect(page.displayCurrency).toBe("INR");
    expect(page.needsReviewCount).toBe(2);
    expect(page.items).toEqual([
      {
        kind: "invoice",
        id: "i1",
        documentId: "d1",
        date: "2026-03-01",
        merchant: "Lulu",
        country: "AE",
        category: "grocery",
        currency: "AED",
        grandTotal: "12.50",
        grandTotalAed: "12.50",
        grandTotalDisplay: "275.12",
        status: "needs_review",
        source: "upload",
        invoiceNo: null,
        docKind: null,
        countsInTotals: true,
        label: null,
        labelNote: null,
      },
    ]);
  });

  it("maps a stopped document (S-34.6)", () => {
    const [row] = parseInvoicePage({
      items: [
        {
          kind: "document",
          id: "d2",
          document_id: "d2",
          date: "2026-03-17",
          status: "password_needed",
          source: "gmail",
          label: "Emirates NBD",
          label_note: "Your card statement",
        },
      ],
    }).items;
    expect(row).toMatchObject({
      kind: "document",
      id: "d2",
      status: "password_needed",
      label: "Emirates NBD",
      labelNote: "Your card statement",
      merchant: null,
      grandTotal: null,
    });
    expect(rowTitle(row)).toBe("Emirates NBD");
    expect(rowTitle({ ...row, label: null })).toBe("Untitled document");
    expect(rowTitle({ ...row, kind: "invoice", merchant: null })).toBe("Unknown merchant");
  });

  it("survives a bad body", () => {
    expect(parseInvoicePage(null)).toEqual({
      items: [],
      total: 0,
      needsReviewCount: 0,
      displayCurrency: "AED",
      behindName: null,
      bankRows: null,
    });
    expect(parseFacets("x")).toEqual({ merchants: [], countries: [], categories: [] });
  });

  it("maps facets", () => {
    expect(
      parseFacets({
        merchants: [{ id: "m1", name: "Spar" }, { id: "m2" }],
        countries: ["AE", 3],
        categories: ["grocery"],
      }),
    ).toEqual({
      merchants: [{ id: "m1", name: "Spar" }],
      countries: ["AE"],
      categories: ["grocery"],
    });
  });
});

describe("formatting", () => {
  it("formats money from decimal strings", () => {
    expect(formatMoney("1234567.5", "AED")).toBe("AED 1,234,567.50");
    expect(formatMoney("0.1", "INR")).toBe("INR 0.10");
    expect(formatMoney("-20", null)).toBe("-20.00");
    expect(formatMoney(null, "AED")).toBe("—");
  });

  it("shows AED first and the original amount next to it", () => {
    expect(formatTotal("4799.00", "INR", "210.45")).toBe("AED 210.45 · ₹4,799");
    expect(formatTotal("4799.50", "INR", "210.47")).toBe("AED 210.47 · ₹4,799.50");
    expect(formatTotal("120", "SAR", "117.48")).toBe("AED 117.48 · SAR 120");
    expect(formatTotal("-20", "USD", "-73.45")).toBe("AED -73.45 · -$20");
  });

  it("shows an AED invoice once, and only the original when there's no AED amount yet", () => {
    expect(formatTotal("21", "AED", "21.00")).toBe("AED 21.00");
    expect(formatTotal("4799", "INR", null)).toBe("INR 4,799.00");
    expect(formatTotal(null, "INR", null)).toBe("—");
  });

  it("puts the display currency first when it isn't AED (S-12.3)", () => {
    const inr = (amount: string | null) => ({ currency: "INR", amount });
    expect(formatTotal("21", "AED", "21.00", inr("457.89"))).toBe("₹457.89 · AED 21.00");
    expect(formatTotal("120", "SAR", "117.48", inr("2561.30"))).toBe("₹2,561.30 · SAR 120");
    // Already in the display currency: its AED amount goes next to it.
    expect(formatTotal("4799", "INR", "210.45", inr("4799"))).toBe("₹4,799 · AED 210.45");
    expect(formatTotal("4799", "INR", null, inr("4799"))).toBe("₹4,799");
    // No rate for the display currency, or AED chosen: as before.
    expect(formatTotal("21", "AED", "21.00", inr(null))).toBe("AED 21.00");
    expect(formatTotal("4799", "INR", "210.45", { currency: "AED", amount: "210.45" })).toBe(
      "AED 210.45 · ₹4,799",
    );
    expect(formatTotal(null, "INR", null, inr(null))).toBe("—");
  });

  it("formats an original amount and a rate", () => {
    expect(formatOriginal("1000.25", "EUR")).toBe("€1,000.25");
    expect(formatOriginal(null, "EUR")).toBe("—");
    expect(formatRate("0.044384217912")).toBe("0.044384");
    expect(formatRate("3.672500000000")).toBe("3.6725");
    expect(formatRate("1.000000000000")).toBe("1");
  });

  it("formats calendar dates without a time zone shift", () => {
    expect(formatInvoiceDate("2026-03-01")).toBe("1 Mar 2026");
    expect(formatInvoiceDate(null)).toBe("—");
  });

  it("labels sources and categories", () => {
    expect(sourceLabel("upload")).toBe("Upload");
    expect(sourceLabel("whatsapp")).toBe("Whatsapp");
    expect(categoryLabel("Home and garden")).toBe("Home and garden");
    expect(categoryLabel(null)).toBe("Uncategorised");
  });
});

describe("possible duplicates (S-17.4)", () => {
  it("can be listed, under their own name", () => {
    expect(INVOICE_STATUSES).toContain("duplicate");
    expect(invoiceStatusLabel("duplicate")).toBe("Possible duplicate");
    expect(invoiceStatusLabel("needs_review")).not.toBe("Possible duplicate");
  });

  it("the Overview alert opens the list filtered to them", () => {
    const params = new URL(DUPLICATES_HREF, "http://x").searchParams;
    expect(filtersFromParams(params).status).toBe("duplicate");
  });
});

describe("order screenshots (S-18.1)", () => {
  it("reads whether a row counts", () => {
    const row = (extra: Record<string, unknown>) =>
      parseInvoicePage({ items: [{ id: "i1", ...extra }] }).items[0];
    expect(row({ doc_kind: "order_screenshot", counts_in_totals: false })).toMatchObject({
      docKind: "order_screenshot",
      countsInTotals: false,
    });
    // Older answers without the field count, as every invoice did before.
    expect(row({}).countsInTotals).toBe(true);
  });

  it("notes a provisional screenshot and a replaced one, nothing else", () => {
    expect(linkNote({ docKind: "order_screenshot", countsInTotals: true })).toBe(
      "Order screenshot",
    );
    expect(linkNote({ docKind: "order_screenshot", countsInTotals: false })).toBe(
      "Replaced by invoice",
    );
    expect(linkNote({ docKind: "tax_invoice", countsInTotals: true })).toBeNull();
  });
});

describe("payment proofs (S-18.2)", () => {
  it("notes an unmatched proof and a linked one", () => {
    expect(linkNote({ docKind: "payment_proof", countsInTotals: true })).toBe(
      "Payment proof, no item details",
    );
    expect(linkNote({ docKind: "payment_proof", countsInTotals: false })).toBe("Linked to invoice");
  });
});

describe("bookings and refunds (S-22.2)", () => {
  it("notes a refund and a booking's document that another one counts for", () => {
    expect(linkNote({ docKind: "refund", countsInTotals: true })).toBe("Refund");
    expect(linkNote({ docKind: "flight_ticket", countsInTotals: false })).toBe(
      "Same booking, counted once",
    );
    expect(linkNote({ docKind: "flight_ticket", countsInTotals: true })).toBeNull();
  });

  it("reads whether a proof counts", () => {
    const [row] = parseInvoicePage({
      items: [{ id: "p1", doc_kind: "payment_proof", counts_in_totals: false }],
    }).items;
    expect(row).toMatchObject({ docKind: "payment_proof", countsInTotals: false });
  });
});

describe("status choices (S-34.6)", () => {
  it("offers stopped documents, except while viewing as a user", () => {
    expect(statusChoices(false)).toEqual([
      "processed",
      "needs_review",
      "duplicate",
      "failed",
      "password_needed",
      "not_a_bill",
      "unclear_image",
      "paused",
    ]);
    expect(statusChoices(true)).toEqual(["processed", "needs_review", "duplicate"]);
  });
});

describe("selecting rows (S-34.6)", () => {
  const row = (id: string, status: string, kind: "invoice" | "document" = "invoice") => ({
    ...parseInvoicePage({ items: [{ id, status, kind }] }).items[0],
  });
  const rows = [row("a", "processed"), row("b", "needs_review"), row("c", "failed", "document")];

  it("ticks and unticks", () => {
    const one = toggled(new Set(), "a", true);
    expect([...one]).toEqual(["a"]);
    expect([...toggled(one, "a", false)]).toEqual([]);
    expect([...toggled(one, "a", true)]).toEqual(["a"]);
  });

  it("knows when every row shown is ticked", () => {
    expect(allSelected(rows, new Set(["a", "b"]))).toBe(false);
    expect(allSelected(rows, new Set(["a", "b", "c", "gone"]))).toBe(true);
    expect(allSelected([], new Set())).toBe(false);
  });

  it("keeps only ticks for rows shown, in their order", () => {
    expect(selectedRows(rows, new Set(["c", "gone", "a"])).map((r) => r.id)).toEqual(["a", "c"]);
  });

  it("approves only invoices waiting for review", () => {
    const needsReviewDocument = row("d", "needs_review", "document");
    expect(approvable([...rows, needsReviewDocument]).map((r) => r.id)).toEqual(["b"]);
  });

  it("counts documents when filtered to a stopped status", () => {
    expect(countLabel(1, "")).toBe("1 invoice");
    expect(countLabel(3, "needs_review")).toBe("3 invoices");
    expect(countLabel(1, "password_needed")).toBe("1 document");
    expect(countLabel(2, "failed")).toBe("2 documents");
  });

  it("words the question and the notices", () => {
    expect(bulkDeleteQuestion(1)).toBe(
      "Delete this document and its file? It stops counting in your spending. This can't be undone.",
    );
    expect(bulkDeleteQuestion(3)).toMatch(/^Delete 3 documents and their files\?/);
    expect(deletedNotice(3, 0)).toBe("Deleted 3 documents.");
    expect(deletedNotice(1, 2)).toBe("Deleted 1 document. 2 were already gone.");
    expect(approvedNotice(2, 0, 0)).toBe("Approved 2 invoices.");
    expect(approvedNotice(1, 1, 1)).toBe(
      "Approved 1 invoice. 1 was no longer waiting for review. 1 couldn't be approved. Try again.",
    );
  });
});
