import { describe, expect, it } from "vitest";

import {
  allProblems,
  backHref,
  categoryBody,
  categorySourceLabel,
  cellProblems,
  deleteQuestion,
  deletePath,
  detailHref,
  emptyLine,
  extrasRows,
  formFromDetail,
  isDirty,
  lineCategories,
  lineProblems,
  parseInvoiceDetail,
  pathLabel,
  problemsAt,
  sourceEmailLine,
  toEditBody,
  trimDecimals,
  lineDetails,
  readRows,
} from "./invoice-detail";

const BODY = {
  id: "inv-1",
  document_id: "doc-1",
  status: "needs_review",
  review_status: "unreviewed",
  doc_kind: "receipt",
  merchant: "Example Mart",
  invoice_no: "1042",
  order_no: null,
  date: "2025-04-03",
  country: "AE",
  currency: "AED",
  subtotal: "20.00",
  tax_total: "1.00",
  discount: null,
  shipping: null,
  grand_total: "31.00",
  fx_rate: "1.000000000000",
  grand_total_aed: "31.00",
  display_currency: "INR",
  grand_total_display: "684.48",
  payment_method: "card",
  card_last4: "9876",
  extras: { category: "grocery", category_fields: { items_count: 3, savings: null } },
  line_items: [
    {
      id: "l1",
      line_no: 1,
      description: "BANANA",
      qty: "1.2500",
      unit: "kg",
      unit_price: "8.0000",
      line_total: "10.00",
      tax_rate: "5.00",
      tax_amount: "0.50",
      hsn_code: null,
      extras: {},
    },
    { id: "l2", line_no: 2, description: "MILK 1L", qty: "2.0000", extras: {} },
  ],
  validation: {
    passed: false,
    checks: { totals: "fail" },
    fields: {
      grand_total: [{ check: "totals", message: "Doesn't add up." }],
      "line_items/1": [{ check: "line_sum", message: "Repeats line 1." }],
      "line_items/0/tax_rate": [{ check: "tax_rates", message: "Not 5%." }],
    },
  },
  corrections_count: 2,
};

describe("parseInvoiceDetail", () => {
  it("reads fields, lines, extras and problems", () => {
    const detail = parseInvoiceDetail(BODY);
    expect(detail).not.toBeNull();
    expect(detail?.header.grand_total).toBe("31.00");
    expect(detail?.fxRate).toBe("1.000000000000");
    expect(detail?.grandTotalAed).toBe("31.00");
    expect(detail?.displayCurrency).toBe("INR");
    expect(detail?.grandTotalDisplay).toBe("684.48");
    expect(detail?.header.order_no).toBeNull();
    expect(detail?.lines.map((l) => l.description)).toEqual(["BANANA", "MILK 1L"]);
    expect(detail?.lines[1].unit).toBeNull();
    expect(detail?.validation?.passed).toBe(false);
    expect(Object.keys(detail?.validation?.fields ?? {})).toHaveLength(3);
    expect(detail?.correctionsCount).toBe(2);
    expect(detail?.duplicateOf).toBeNull();
    expect(detail?.possibleDuplicateOf).toBeNull();
    expect(detail?.countsInTotals).toBe(true);
    expect(detail?.linkedInvoiceId).toBeNull();
    expect(detail?.paidWith).toEqual([]);
    expect(detail?.paymentType).toBeNull();
  });

  it("reads what paid for it, and the payment type shown during view-as (S-28.3)", () => {
    const detail = parseInvoiceDetail({
      ...BODY,
      paid_with: [{ account: "Travel card ••4821", on: "2026-11-03" }],
      payment_type: "card",
    });
    expect(detail?.paidWith).toEqual([{ account: "Travel card ••4821", on: "2026-11-03" }]);
    expect(detail?.paymentType).toBe("card");
  });

  it("reads the invoice that replaced an order screenshot", () => {
    const detail = parseInvoiceDetail({
      ...BODY,
      doc_kind: "order_screenshot",
      counts_in_totals: false,
      linked_invoice_id: "inv-2",
    });
    expect(detail?.docKind).toBe("order_screenshot");
    expect(detail?.countsInTotals).toBe(false);
    expect(detail?.linkedInvoiceId).toBe("inv-2");
  });

  it("reads the invoice a near-duplicate repeats", () => {
    const detail = parseInvoiceDetail({ ...BODY, status: "duplicate", duplicate_of: "inv-1" });
    expect(detail?.status).toBe("duplicate");
    expect(detail?.duplicateOf).toBe("inv-1");
  });

  it("reads the earlier invoice a counted one may duplicate (S-36.4)", () => {
    const detail = parseInvoiceDetail({ ...BODY, possible_duplicate_of: "inv-1" });
    expect(detail?.status).toBe(BODY.status);
    expect(detail?.possibleDuplicateOf).toBe("inv-1");
  });

  it("refuses a body without ids", () => {
    expect(parseInvoiceDetail({})).toBeNull();
    expect(parseInvoiceDetail(null)).toBeNull();
  });

  it("keeps a missing validation as null", () => {
    expect(parseInvoiceDetail({ ...BODY, validation: null })?.validation).toBeNull();
  });

  it("reads the email an invoice was imported from (S-32.1)", () => {
    const detail = parseInvoiceDetail({
      ...BODY,
      source: "gmail",
      source_email: {
        from_name: "Noon",
        from_email: "orders@noon.com",
        subject: "Your order N123 is confirmed",
        sent_at: "2026-11-12T21:30:00Z",
      },
    });
    expect(detail?.sourceEmail).toEqual({
      fromName: "Noon",
      fromEmail: "orders@noon.com",
      subject: "Your order N123 is confirmed",
      sentAt: "2026-11-12T21:30:00Z",
    });
    expect(sourceEmailLine(detail!.sourceEmail!, "UTC")).toBe("Noon · 12 Nov 2026");
    expect(sourceEmailLine(detail!.sourceEmail!, "Asia/Dubai")).toBe("Noon · 13 Nov 2026");
  });

  it("has no source email for an upload or an empty one", () => {
    expect(parseInvoiceDetail(BODY)?.sourceEmail).toBeNull();
    expect(parseInvoiceDetail({ ...BODY, source_email: {} })?.sourceEmail).toBeNull();
    const bare = { fromName: null, fromEmail: "a@b.ae", subject: null, sentAt: "not a date" };
    expect(sourceEmailLine(bare)).toBe("a@b.ae");
  });
});

describe("the form", () => {
  const detail = parseInvoiceDetail(BODY)!;

  it("turns blanks into null and upper-cases codes", () => {
    const form = formFromDetail(detail);
    form.header.grand_total = " 21.00 ";
    form.header.currency = "aed";
    form.header.invoice_no = "";
    const body = toEditBody(form);
    expect(body.grand_total).toBe("21.00");
    expect(body.currency).toBe("AED");
    expect(body.invoice_no).toBeNull();
    expect(body.order_no).toBeNull();
    const lines = body.line_items as Record<string, unknown>[];
    expect(lines[0]).toMatchObject({ id: "l1", description: "BANANA", qty: "1.25" });
    expect(lines[1].unit).toBeNull();
  });

  it("sends added lines without an id, in form order", () => {
    const form = formFromDetail(detail);
    form.lines = [form.lines[1], { ...emptyLine("new-1"), description: "BREAD" }];
    const lines = toEditBody(form).line_items as Record<string, unknown>[];
    expect(lines.map((l) => l.id)).toEqual(["l2", null]);
    expect(lines[1].description).toBe("BREAD");
  });

  it("is dirty only when a value changes", () => {
    const saved = formFromDetail(detail);
    const form = formFromDetail(detail);
    expect(isDirty(form, saved)).toBe(false);
    form.header.grand_total = "31.00 ";
    expect(isDirty(form, saved)).toBe(false);
    form.header.grand_total = "21.00";
    expect(isDirty(form, saved)).toBe(true);
    const removed = { ...saved, lines: saved.lines.slice(1) };
    expect(isDirty(removed, saved)).toBe(true);
  });
});

describe("problems", () => {
  const detail = parseInvoiceDetail(BODY)!;
  const form = formFromDetail(detail);

  it("finds a header field's problems", () => {
    expect(problemsAt(detail.validation, "grand_total")[0].message).toBe("Doesn't add up.");
    expect(problemsAt(detail.validation, "date")).toEqual([]);
    expect(problemsAt(null, "grand_total")).toEqual([]);
  });

  it("follows a line by where it was when loaded", () => {
    const [banana, milk] = form.lines;
    expect(cellProblems(detail.validation, banana, "tax_rate")).toHaveLength(1);
    expect(lineProblems(detail.validation, milk)[0].message).toBe("Repeats line 1.");
    // Banana deleted: milk is now first, but its problem stays with it.
    expect(lineProblems(detail.validation, { ...milk })).toHaveLength(1);
    expect(lineProblems(detail.validation, emptyLine("x"))).toEqual([]);
  });

  it("lists every problem with a label", () => {
    expect(allProblems(detail.validation)).toHaveLength(3);
    expect(pathLabel("grand_total")).toBe("Total");
    expect(pathLabel("line_items/1")).toBe("Line 2");
    expect(pathLabel("line_items/0/tax_rate")).toBe("Line 1 tax %");
    expect(pathLabel("extras/type_fields/gstin")).toBe("Gstin");
  });
});

describe("extrasRows", () => {
  it("flattens category and type fields and drops empty values", () => {
    expect(
      extrasRows({
        category: "grocery",
        category_fields: { items_count: 3, savings: null },
        type_fields: { trn: "100000000000003" },
      }),
    ).toEqual([
      { label: "Category", value: "grocery" },
      { label: "Items count", value: "3" },
      { label: "Trn", value: "100000000000003" },
    ]);
  });

  it("shows travel lists as one readable row per item, never as JSON", () => {
    expect(
      extrasRows({
        category_fields: {
          booking_reference: "K7QX2M",
          passengers: [{ name: "SHARMA/ASHA MS", passenger_type: "adult", ticket_number: null }],
          segments: [
            {
              origin: "DXB",
              destination: "LHR",
              departure_date: "2027-01-14",
              flight_number: "EK 1",
              cabin: null,
            },
            {
              origin: "LHR",
              destination: "DXB",
              departure_date: "2027-01-28",
              flight_number: "EK 2",
              cabin: null,
            },
          ],
          add_ons: [],
          tags: ["a", null, "b"],
          seat: { row: 32, letter: "A" },
        },
      }),
    ).toEqual([
      { label: "Booking reference", value: "K7QX2M" },
      { label: "Passenger", value: "SHARMA/ASHA MS · adult" },
      { label: "Segment 1", value: "DXB → LHR · 2027-01-14 · EK 1" },
      { label: "Segment 2", value: "LHR → DXB · 2027-01-28 · EK 2" },
      { label: "Tags", value: "a, b" },
      { label: "Seat", value: "32 · A" },
    ]);
  });
});

describe("links", () => {
  it("carries the list's filters to the detail page and back", () => {
    const href = detailHref("inv 1", "status=needs_review&page=2");
    expect(href).toBe("/invoices/inv%201?from=status%3Dneeds_review%26page%3D2");
    const from = new URL(href, "http://x").searchParams.get("from");
    expect(backHref(from)).toBe("/invoices?status=needs_review&page=2");
  });

  it("goes back to the plain list without filters", () => {
    expect(detailHref("a", "")).toBe("/invoices/a");
    expect(backHref(null)).toBe("/invoices");
    expect(backHref("")).toBe("/invoices");
  });

  it("never leaves the invoices page", () => {
    expect(backHref("//evil.example/x")).toMatch(/^\/invoices\?/);
  });
});

describe("trimDecimals", () => {
  it("keeps two decimals and any that matter", () => {
    expect(trimDecimals("100.0000")).toBe("100.00");
    expect(trimDecimals("1.2500")).toBe("1.25");
    expect(trimDecimals("1.2350")).toBe("1.235");
    expect(trimDecimals("0.0001")).toBe("0.0001");
    expect(trimDecimals("5")).toBe("5");
    expect(trimDecimals("")).toBe("");
  });
});

describe("item categories (S-13.2)", () => {
  const withCategories = {
    ...BODY,
    line_items: [
      {
        ...BODY.line_items[0],
        category_id: "c-produce",
        category: "Groceries > Produce",
        category_source: "rule",
      },
      {
        ...BODY.line_items[1],
        category_id: "c-dairy",
        category: "Groceries > Dairy",
        category_source: "made-up",
      },
      { id: "l3", line_no: 3, description: "THING", category_id: null, category_source: "ai" },
    ],
  };

  it("reads each line's category and how it was chosen", () => {
    const detail = parseInvoiceDetail(withCategories)!;
    expect(lineCategories(detail)).toEqual({
      l1: { categoryId: "c-produce", category: "Groceries > Produce", categorySource: "rule" },
      l2: { categoryId: "c-dairy", category: "Groceries > Dairy", categorySource: null },
      l3: { categoryId: null, category: null, categorySource: null },
    });
  });

  it("treats a detail without categories as uncategorised", () => {
    const detail = parseInvoiceDetail(BODY)!;
    expect(detail.lines[0].categoryId).toBeNull();
  });

  it("keeps categories out of the edit form's body", () => {
    const body = toEditBody(formFromDetail(parseInvoiceDetail(withCategories)!));
    const lines = body.line_items as Record<string, unknown>[];
    expect(Object.keys(lines[0])).not.toContain("category_id");
  });

  it("sends an empty choice as null", () => {
    expect(categoryBody("")).toEqual({ category_id: null });
    expect(categoryBody("c-dairy")).toEqual({ category_id: "c-dairy" });
  });

  it("labels where a category came from", () => {
    expect(categorySourceLabel("user")).toBe("Set by you");
    expect(categorySourceLabel("override")).toBe("Your earlier choice");
    expect(categorySourceLabel("ai")).toBe("Automatic");
    expect(categorySourceLabel("cache")).toBe("Automatic");
    expect(categorySourceLabel(null)).toBeNull();
  });
});

describe("deleting an invoice", () => {
  it("deletes its document, which takes the invoice and its file with it", () => {
    expect(deletePath({ documentId: "doc 1/2" })).toBe("/documents/doc%201%2F2");
  });

  it("names the merchant and says it can't be undone", () => {
    expect(deleteQuestion({ header: { merchant: "CRED" } })).toBe(
      "Delete the invoice from CRED and its file? It stops counting in your spending. This can't be undone.",
    );
    expect(deleteQuestion({ header: { merchant: "  " } })).toBe(
      "Delete this invoice and its file? It stops counting in your spending. This can't be undone.",
    );
    expect(deleteQuestion({ header: { merchant: null } })).toBe(
      "Delete this invoice and its file? It stops counting in your spending. This can't be undone.",
    );
  });

  it("names the amount too, AED first (S-35.8)", () => {
    expect(
      deleteQuestion({ header: { merchant: "CRED", grand_total: "64", currency: "AED" } }),
    ).toBe(
      "Delete the invoice from CRED for AED 64.00 and its file? It stops counting in your spending. This can't be undone.",
    );
    expect(
      deleteQuestion({
        header: { merchant: null, grand_total: "1500", currency: "INR" },
        grandTotalAed: "66.15",
      }),
    ).toBe(
      "Delete this invoice for AED 66.15 · ₹1,500 and its file? It stops counting in your spending. This can't be undone.",
    );
  });
});

describe("reading an invoice (S-35.7)", () => {
  const blank = {
    description: null,
    qty: null,
    unit: null,
    unit_price: null,
    line_total: null,
    tax_rate: null,
    tax_amount: null,
    hsn_code: null,
  };

  it("sums up a line under its description", () => {
    expect(
      lineDetails({
        ...blank,
        qty: "2.0000",
        unit: "kg",
        unit_price: "10.5000",
        tax_rate: "5.00",
        tax_amount: "1.05",
        hsn_code: "1006",
      }),
    ).toBe("2.00 kg × 10.50 · Tax 5.00% 1.05 · HSN 1006");
    expect(lineDetails({ ...blank, qty: "3" })).toBe("3");
    expect(lineDetails({ ...blank, unit_price: "4.50" })).toBe("4.50 each");
    expect(lineDetails({ ...blank, tax_amount: "0.50" })).toBe("Tax 0.50");
    expect(lineDetails(blank)).toBe("");
  });

  it("lists only the details that have a value", () => {
    const header = Object.fromEntries(
      [
        "merchant",
        "invoice_no",
        "order_no",
        "date",
        "country",
        "currency",
        "subtotal",
        "tax_total",
        "discount",
        "shipping",
        "grand_total",
        "payment_method",
      ].map((f) => [f, null]),
    ) as Parameters<typeof readRows>[0];
    expect(readRows(header)).toEqual([]);
    const rows = readRows({ ...header, invoice_no: "INV-1", date: "2026-01-02", discount: " " });
    expect(rows).toEqual([{ field: "invoice_no", label: "Invoice number", value: "INV-1" }]);
  });
});
