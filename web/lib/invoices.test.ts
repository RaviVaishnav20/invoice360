import { describe, expect, it } from "vitest";

import {
  DEFAULT_FILTERS,
  PAGE_SIZE,
  categoryLabel,
  filtersFromParams,
  filtersToParams,
  formatInvoiceDate,
  formatMoney,
  invoiceListPath,
  isFiltered,
  nextSort,
  pageCount,
  parseFacets,
  parseInvoicePage,
  sourceLabel,
  withFilter,
} from "./invoices";

describe("filters in the URL", () => {
  it("reads defaults from an empty query", () => {
    expect(filtersFromParams(new URLSearchParams())).toEqual(DEFAULT_FILTERS);
  });

  it("round-trips every filter", () => {
    const filters = {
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

describe("filter changes", () => {
  it("go back to page 1", () => {
    const on3 = { ...DEFAULT_FILTERS, page: 3 };
    expect(withFilter(on3, { country: "IN" })).toMatchObject({ country: "IN", page: 1 });
  });

  it("flip the order on the same column and pick a natural order on a new one", () => {
    expect(nextSort(DEFAULT_FILTERS, "date")).toMatchObject({ sort: "date", order: "asc" });
    expect(nextSort(DEFAULT_FILTERS, "merchant")).toMatchObject({
      sort: "merchant",
      order: "asc",
    });
    expect(nextSort(DEFAULT_FILTERS, "total")).toMatchObject({ sort: "total", order: "desc" });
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
          status: "needs_review",
          source: "upload",
          invoice_no: null,
        },
        { merchant: "no id" },
      ],
      total: 7,
      needs_review_count: 2,
    });
    expect(page.total).toBe(7);
    expect(page.needsReviewCount).toBe(2);
    expect(page.items).toEqual([
      {
        id: "i1",
        documentId: "d1",
        date: "2026-03-01",
        merchant: "Lulu",
        country: "AE",
        category: "grocery",
        currency: "AED",
        grandTotal: "12.50",
        status: "needs_review",
        source: "upload",
        invoiceNo: null,
      },
    ]);
  });

  it("survives a bad body", () => {
    expect(parseInvoicePage(null)).toEqual({ items: [], total: 0, needsReviewCount: 0 });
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

  it("formats calendar dates without a time zone shift", () => {
    expect(formatInvoiceDate("2026-03-01")).toBe("1 Mar 2026");
    expect(formatInvoiceDate(null)).toBe("—");
  });

  it("labels sources and categories", () => {
    expect(sourceLabel("upload")).toBe("Upload");
    expect(sourceLabel("whatsapp")).toBe("Whatsapp");
    expect(categoryLabel("home_improvement")).toBe("Home improvement");
    expect(categoryLabel(null)).toBe("—");
  });
});
