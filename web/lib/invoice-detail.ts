// Invoice detail and editing (S-8.2): parsing `GET /invoices/{id}`, the form, and its problems.

import { formatTotal } from "@/lib/invoices";
import { parsePaidWith, type PaidWith } from "@/lib/payments";
import { parseSourceEmail, sourceEmailLine, type SourceEmail } from "@/lib/source-email";

const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);
const record = (value: unknown): Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};

/** Header fields of the form, in the order they're shown. */
export const HEADER_FIELDS = [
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
  "card_last4",
] as const;
export type HeaderField = (typeof HEADER_FIELDS)[number];

export const LINE_FIELDS = [
  "description",
  "qty",
  "unit",
  "unit_price",
  "line_total",
  "tax_rate",
  "tax_amount",
  "hsn_code",
] as const;
export type LineField = (typeof LINE_FIELDS)[number];

export const FIELD_LABELS: Record<HeaderField | LineField, string> = {
  merchant: "Merchant",
  invoice_no: "Invoice number",
  order_no: "Order number",
  date: "Date",
  country: "Country",
  currency: "Currency",
  subtotal: "Subtotal",
  tax_total: "Tax",
  discount: "Discount",
  shipping: "Shipping",
  grand_total: "Total",
  payment_method: "Payment method",
  card_last4: "Card last 4",
  description: "Description",
  qty: "Qty",
  unit: "Unit",
  unit_price: "Unit price",
  line_total: "Line total",
  tax_rate: "Tax %",
  tax_amount: "Tax amount",
  hsn_code: "HSN",
};

export type Problem = { check: string; message: string };

export type Validation = {
  passed: boolean;
  fields: Record<string, Problem[]>;
};

/** How an item's category was chosen (S-13.2). */
export type CategorySource = "override" | "rule" | "cache" | "ai" | "user";
const CATEGORY_SOURCES: readonly string[] = ["override", "rule", "cache", "ai", "user"];

/** An item's category: its id, "Parent > Child" label and how it was chosen; all null when the
 * item has none. */
export type LineCategory = {
  categoryId: string | null;
  category: string | null;
  categorySource: CategorySource | null;
};

export type DetailLine = { id: string; lineNo: number } & Record<LineField, string | null> &
  LineCategory;

export type InvoiceDetail = {
  id: string;
  documentId: string;
  status: string;
  reviewStatus: string;
  docKind: string | null;
  header: Record<HeaderField, string | null>;
  /** As saved (S-12.2): AED per 1 unit of the currency on the invoice date, and the total in AED. */
  fxRate: string | null;
  grandTotalAed: string | null;
  /** The user's display currency and the total in it, for display only (S-12.3). */
  displayCurrency: string;
  grandTotalDisplay: string | null;
  lines: DetailLine[];
  extras: Record<string, unknown>;
  /** Its spending category (S-35.8): the top-level one holding most of its lines' amount. */
  category: string | null;
  validation: Validation | null;
  correctionsCount: number;
  /** A near-duplicate (status `duplicate`, S-17.4): the invoice it repeats, if it's still there. */
  duplicateOf: string | null;
  /** Counted, but maybe the same as this earlier invoice (S-36.4): its page asks. */
  possibleDuplicateOf: string | null;
  /** False for an order screenshot replaced by its invoice (S-18.1) or a payment proof linked to
   * the invoice it paid (S-18.2), which `linkedInvoiceId` points at while it is still there. */
  countsInTotals: boolean;
  linkedInvoiceId: string | null;
  /** What paid for it (S-28.3), oldest first; its line items were paid the same way. */
  paidWith: PaidWith[];
  /** The account the user said paid it (S-34.9), used while no statement row is linked. */
  paidAccountId: string | null;
  /** card, bank, wallet or cash: all an admin sees of a payment, during "view as" only. */
  paymentType: string | null;
  /** The Gmail email it was imported from (S-32.1). Never during "view as". */
  sourceEmail: SourceEmail | null;
};

export { sourceEmailLine, type SourceEmail };

function parseValidation(value: unknown): Validation | null {
  if (value === null || typeof value !== "object") return null;
  const v = record(value);
  const fields: Record<string, Problem[]> = {};
  for (const [path, problems] of Object.entries(record(v.fields))) {
    if (!Array.isArray(problems)) continue;
    const list = problems.flatMap((p: unknown): Problem[] => {
      const r = record(p);
      const message = text(r.message);
      return message ? [{ check: text(r.check) ?? "", message }] : [];
    });
    if (list.length) fields[path] = list;
  }
  return { passed: v.passed === true, fields };
}

/** `GET /invoices/{id}` (and the `PUT` reply) → the detail; null when it doesn't fit. */
export function parseInvoiceDetail(body: unknown): InvoiceDetail | null {
  const b = record(body);
  const id = text(b.id);
  const documentId = text(b.document_id);
  if (!id || !documentId) return null;
  const header = Object.fromEntries(HEADER_FIELDS.map((f) => [f, text(b[f])])) as Record<
    HeaderField,
    string | null
  >;
  const lines = (Array.isArray(b.line_items) ? b.line_items : []).flatMap(
    (line: unknown): DetailLine[] => {
      const r = record(line);
      const lineId = text(r.id);
      if (!lineId) return [];
      const values = Object.fromEntries(LINE_FIELDS.map((f) => [f, text(r[f])])) as Record<
        LineField,
        string | null
      >;
      return [
        {
          id: lineId,
          lineNo: typeof r.line_no === "number" ? r.line_no : 0,
          ...values,
          ...parseLineCategory(r),
        },
      ];
    },
  );
  return {
    id,
    documentId,
    status: text(b.status) ?? "processed",
    reviewStatus: text(b.review_status) ?? "unreviewed",
    docKind: text(b.doc_kind),
    header,
    fxRate: text(b.fx_rate),
    grandTotalAed: text(b.grand_total_aed),
    displayCurrency: text(b.display_currency) ?? "AED",
    grandTotalDisplay: text(b.grand_total_display),
    lines,
    extras: record(b.extras),
    category: text(b.category),
    validation: parseValidation(b.validation),
    correctionsCount: typeof b.corrections_count === "number" ? b.corrections_count : 0,
    duplicateOf: text(b.duplicate_of),
    possibleDuplicateOf: text(b.possible_duplicate_of),
    countsInTotals: b.counts_in_totals !== false,
    linkedInvoiceId: text(b.linked_invoice_id),
    paidWith: parsePaidWith(b.paid_with),
    paidAccountId: text(b.paid_account_id),
    paymentType: text(b.payment_type),
    sourceEmail: parseSourceEmail(b.source_email),
  };
}

function parseLineCategory(r: Record<string, unknown>): LineCategory {
  const categoryId = text(r.category_id);
  if (!categoryId) return { categoryId: null, category: null, categorySource: null };
  const source = text(r.category_source);
  return {
    categoryId,
    category: text(r.category),
    categorySource: source && CATEGORY_SOURCES.includes(source) ? (source as CategorySource) : null,
  };
}

// --- Item categories (S-13.2): picked one line at a time, saved at once ---

/** Each saved line's category, by line id: what the category pickers show. */
export function lineCategories(detail: InvoiceDetail): Record<string, LineCategory> {
  return Object.fromEntries(
    detail.lines.map((line) => [
      line.id,
      {
        categoryId: line.categoryId,
        category: line.category,
        categorySource: line.categorySource,
      },
    ]),
  );
}

/** The body of `PUT /invoices/{id}/lines/{line_id}/category`: "" clears the category. */
export function categoryBody(categoryId: string): { category_id: string | null } {
  return { category_id: categoryId || null };
}

/** A short note on how the category was chosen, shown under the picker. */
export function categorySourceLabel(source: CategorySource | null): string | null {
  switch (source) {
    case "user":
      return "Set by you";
    case "override":
      return "Your earlier choice";
    case "rule":
    case "cache":
    case "ai":
      return "Automatic";
    default:
      return null;
  }
}

// --- Reading (S-35.7): the invoice as saved, before "Edit" ---

/** Header fields shown while reading, below the merchant and total; empty ones are left out. */
const READ_FIELDS = [
  "invoice_no",
  "order_no",
  "country",
  "currency",
  "subtotal",
  "tax_total",
  "discount",
  "shipping",
  "payment_method",
] as const satisfies readonly HeaderField[];

/** The details listed while reading, in order, with a value; the date is shown in the heading. */
export function readRows(
  header: Record<HeaderField, string | null>,
): { field: HeaderField; label: string; value: string }[] {
  return READ_FIELDS.flatMap((field) => {
    const value = header[field]?.trim();
    return value ? [{ field, label: FIELD_LABELS[field], value }] : [];
  });
}

/** The small line under an item's description while reading: "2 kg × 10.50 · Tax 5% 1.05 · HSN
 * 1006". Parts with no value are left out; "" when none has one. */
export function lineDetails(line: Pick<DetailLine, LineField>): string {
  const qty = line.qty ? trimDecimals(line.qty) : null;
  const price = line.unit_price ? trimDecimals(line.unit_price) : null;
  const amount = [qty, line.unit].filter(Boolean).join(" ");
  const each = amount && price ? `${amount} × ${price}` : amount || (price ? `${price} each` : "");
  const rate = line.tax_rate ? `${trimDecimals(line.tax_rate)}%` : null;
  const tax =
    rate || line.tax_amount ? ["Tax", rate, line.tax_amount].filter(Boolean).join(" ") : "";
  const hsn = line.hsn_code ? `HSN ${line.hsn_code}` : "";
  return [each, tax, hsn].filter(Boolean).join(" · ");
}

// --- The form: every value as the text in its input ---

/** "100.0000" → "100.00", "1.2500" → "1.25": quantities and unit prices are stored with 4
 * decimals, but extra zeros past 2 only crowd the input. The API compares numbers, not text. */
export function trimDecimals(value: string): string {
  const match = /^(-?\d+\.\d\d)(\d*?)0*$/.exec(value);
  return match ? match[1] + match[2] : value;
}

export type LineForm = {
  /** A stable key for React, also for lines not saved yet. */
  key: string;
  id: string | null;
  /** The line's position when loaded (0-based), which problem paths refer to; null when added. */
  savedIndex: number | null;
} & Record<LineField, string>;

export type InvoiceForm = {
  header: Record<HeaderField, string>;
  lines: LineForm[];
};

export function formFromDetail(detail: InvoiceDetail): InvoiceForm {
  return {
    header: Object.fromEntries(HEADER_FIELDS.map((f) => [f, detail.header[f] ?? ""])) as Record<
      HeaderField,
      string
    >,
    lines: detail.lines.map((line, i) => ({
      key: line.id,
      id: line.id,
      savedIndex: i,
      ...(Object.fromEntries(
        LINE_FIELDS.map((f) => [
          f,
          f === "qty" || f === "unit_price" ? trimDecimals(line[f] ?? "") : (line[f] ?? ""),
        ]),
      ) as Record<LineField, string>),
    })),
  };
}

export function emptyLine(key: string): LineForm {
  return {
    key,
    id: null,
    savedIndex: null,
    ...(Object.fromEntries(LINE_FIELDS.map((f) => [f, ""])) as Record<LineField, string>),
  };
}

const UPPER: ReadonlySet<string> = new Set(["country", "currency"]);

function value(field: string, raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  return UPPER.has(field) ? trimmed.toUpperCase() : trimmed;
}

/** The form as the body of `PUT /invoices/{id}`: blanks become null; amounts stay strings. */
export function toEditBody(form: InvoiceForm): Record<string, unknown> {
  const body: Record<string, unknown> = {};
  for (const f of HEADER_FIELDS) body[f] = value(f, form.header[f]);
  body.line_items = form.lines.map((line) => {
    const out: Record<string, unknown> = { id: line.id };
    for (const f of LINE_FIELDS) out[f] = value(f, line[f]);
    return out;
  });
  return body;
}

export function isDirty(form: InvoiceForm, saved: InvoiceForm): boolean {
  return JSON.stringify(toEditBody(form)) !== JSON.stringify(toEditBody(saved));
}

// --- Problems, by field path (`grand_total`, `line_items/2/qty`, `line_items/5`) ---

export function problemsAt(validation: Validation | null, path: string): Problem[] {
  return validation?.fields[path] ?? [];
}

/** Problems with a whole line (a repeat), as opposed to one of its cells. */
export function lineProblems(validation: Validation | null, line: LineForm): Problem[] {
  return line.savedIndex === null ? [] : problemsAt(validation, `line_items/${line.savedIndex}`);
}

export function cellProblems(
  validation: Validation | null,
  line: LineForm,
  field: LineField,
): Problem[] {
  return line.savedIndex === null
    ? []
    : problemsAt(validation, `line_items/${line.savedIndex}/${field}`);
}

const LINE_PATH = /^line_items\/(\d+)(?:\/(\w+))?$/;

/** A short name for a problem's field, for the summary: "Total", "Line 3 qty", "Gstin". */
export function pathLabel(path: string): string {
  const line = LINE_PATH.exec(path);
  if (line) {
    const [, index, field] = line;
    const name = field ? (FIELD_LABELS[field as LineField] ?? field) : "";
    return `Line ${Number(index) + 1}${name ? ` ${name.toLowerCase()}` : ""}`;
  }
  if (path in FIELD_LABELS) return FIELD_LABELS[path as HeaderField];
  const last = path.split("/").pop() ?? path;
  const words = last.replace(/[_-]+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : path;
}

/** Every problem, for the summary at the top of the form. */
export function allProblems(validation: Validation | null): { path: string; message: string }[] {
  if (!validation) return [];
  return Object.entries(validation.fields).flatMap(([path, problems]) =>
    problems.map((p) => ({ path, message: p.message })),
  );
}

const isEmpty = (v: unknown) => v === null || v === undefined || v === "";

/** One object as a line of its values: `DXB → LHR · 2026-12-10 · EK 1`. Origin and destination
 * (travel segments, S-22.1) are joined with an arrow; nested values are left out. */
function objectText(o: Record<string, unknown>): string {
  const parts: string[] = [];
  const { origin, destination, ...rest } = o;
  if (!isEmpty(origin) || !isEmpty(destination)) {
    parts.push(
      `${isEmpty(origin) ? "?" : String(origin)} → ${isEmpty(destination) ? "?" : String(destination)}`,
    );
  }
  for (const v of Object.values(rest)) {
    if (!isEmpty(v) && typeof v !== "object") parts.push(String(v));
  }
  return parts.join(" · ");
}

/** "Segments" → "Segment", for one row per item of a list. */
function singular(label: string): string {
  return label.endsWith("s") && !label.endsWith("ss") ? label.slice(0, -1) : label;
}

/** The read-only extras as label/value rows: category fields and type fields, flattened. A list
 * of values is one row; a list of objects (passengers, segments) is one row per item. */
export function extrasRows(extras: Record<string, unknown>): { label: string; value: string }[] {
  const rows: { label: string; value: string }[] = [];
  const push = (label: string, value: string) => {
    if (value) rows.push({ label, value });
  };
  const add = (key: string, v: unknown) => {
    if (isEmpty(v)) return;
    const label = pathLabel(key);
    if (Array.isArray(v)) {
      const items = v.filter((item) => !isEmpty(item));
      if (items.every((item) => typeof item !== "object")) {
        push(label, items.map(String).join(", "));
        return;
      }
      items.forEach((item, i) => {
        const text =
          typeof item === "object" ? objectText(item as Record<string, unknown>) : String(item);
        push(items.length > 1 ? `${singular(label)} ${i + 1}` : singular(label), text);
      });
      return;
    }
    if (typeof v === "object") {
      push(label, objectText(v as Record<string, unknown>));
      return;
    }
    push(label, String(v));
  };
  for (const [key, v] of Object.entries(extras)) {
    if ((key === "category_fields" || key === "type_fields") && v && typeof v === "object") {
      for (const [inner, innerValue] of Object.entries(v as Record<string, unknown>)) {
        add(inner, innerValue);
      }
    } else {
      add(key, v);
    }
  }
  return rows;
}

// --- Links between the list and the detail page; the list's filters travel in `from` ---

export function detailHref(id: string, listQuery: string): string {
  const path = `/invoices/${encodeURIComponent(id)}`;
  return listQuery ? `${path}?${new URLSearchParams({ from: listQuery })}` : path;
}

/** Deleting an invoice deletes its document: the invoice, its line items and its file go with it,
 * and every total stops counting it. */
export function deletePath(detail: Pick<InvoiceDetail, "documentId">): string {
  return `/documents/${encodeURIComponent(detail.documentId)}`;
}

/** The question asked before deleting an invoice: it names the merchant and the amount, AED
 * first (S-35.8), so the right one goes. */
export function deleteQuestion(detail: {
  header: { merchant: string | null; grand_total?: string | null; currency?: string | null };
  grandTotalAed?: string | null;
}): string {
  const merchant = detail.header.merchant?.trim();
  const total = detail.header.grand_total?.trim() || null;
  const amount = total
    ? formatTotal(total, detail.header.currency?.trim() || null, detail.grandTotalAed ?? null)
    : null;
  const what =
    (merchant ? `the invoice from ${merchant}` : "this invoice") + (amount ? ` for ${amount}` : "");
  return `Delete ${what} and its file? It stops counting in your spending. This can't be undone.`;
}

/** Back to the list with its filters. Only a query string is kept, so it can't leave the page. */
export function backHref(from: string | null): string {
  const query = from ? new URLSearchParams(from).toString() : "";
  return query ? `/invoices?${query}` : "/invoices";
}

/** `PUT /invoices/{id}/paid-with` (S-34.9). */
export function paidWithPath(invoiceId: string): string {
  return `/invoices/${encodeURIComponent(invoiceId)}/paid-with`;
}

/** The body of that `PUT`: an account's id, or "" to clear it. */
export function paidWithBody(accountId: string): { account_id: string | null } {
  return { account_id: accountId || null };
}
