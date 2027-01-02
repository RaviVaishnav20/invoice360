// The invoice list (S-8.1): filters kept in the URL, the API query, and parsing its answers.

import { cleanSelector } from "@/lib/behind";
import {
  NO_EXCLUSIONS,
  appendExclusionParams,
  appendExclusions,
  exclusionsFromParams,
  hasExclusions,
  type Exclusions,
} from "@/lib/exclusions";
import { nextSortState, type SortOrder } from "@/lib/sort";
import { statusChip } from "@/lib/upload";

export const SORT_KEYS = [
  "date",
  "merchant",
  "country",
  "category",
  "total",
  "status",
  "source",
] as const;
export type SortKey = (typeof SORT_KEYS)[number];
export type { SortOrder };

/** Statuses a saved invoice's document can have. A `duplicate` is a near-duplicate (S-17.4):
 * kept, but not counted. */
export const INVOICE_STATUSES = ["processed", "needs_review", "duplicate"] as const;

/** Statuses a document stops at before an invoice is made (S-34.6): listed too, as documents. */
export const STOPPED_STATUSES = [
  "failed",
  "password_needed",
  "not_a_bill",
  "unclear_image",
  "paused",
] as const;

/** The Status filter's choices. During "view as" only invoices are listed (spending only, §13). */
export function statusChoices(viewAs: boolean): readonly string[] {
  return viewAs ? INVOICE_STATUSES : [...INVOICE_STATUSES, ...STOPPED_STATUSES];
}

/** The Overview's "possible duplicates" alert opens this list (S-17.4). */
export const DUPLICATES_HREF = "/invoices?status=duplicate";

/** A status as the invoice list's filter names it. */
export function invoiceStatusLabel(status: string): string {
  return status === "duplicate" ? "Possible duplicate" : statusChip(status).label;
}

/**
 * A short note for the list and the detail page, or null for any other invoice:
 * - an order screenshot (S-18.1) counts until the invoice of its order arrives, then is replaced;
 * - a payment proof (S-18.2) counts, with no item details, until it is linked to the invoice it
 *   paid;
 * - a refund (S-22.2) always counts, as a negative amount;
 * - any other invoice that doesn't count is one document of a booking another one counts for
 *   (S-22.2).
 */
export function linkNote(invoice: {
  docKind: string | null;
  countsInTotals: boolean;
}): string | null {
  if (invoice.docKind === "order_screenshot") {
    return invoice.countsInTotals ? "Order screenshot" : "Replaced by invoice";
  }
  if (invoice.docKind === "payment_proof") {
    return invoice.countsInTotals ? "Payment proof, no item details" : "Linked to invoice";
  }
  if (invoice.docKind === "refund") return "Refund";
  if (!invoice.countsInTotals) return "Same booking, counted once";
  return null;
}

export const PAGE_SIZE = 50;

/** A missing merchant or country, in the merchant and country filters (S-34.9). */
export const UNKNOWN = "unknown";

export type InvoiceFilters = Exclusions & {
  dateFrom: string; // YYYY-MM-DD or ""
  dateTo: string;
  merchantId: string; // a merchant's id, or UNKNOWN
  country: string; // a country code, or UNKNOWN
  /** The Overview row the list shows the invoices behind (S-34.9), as `category:<id>`; "" for
   * none. Then the dates and country are the Overview's, and its exclusions apply. */
  behind: string;
  category: string;
  status: string;
  q: string;
  sort: SortKey;
  order: SortOrder;
  page: number; // from 1
};

export const DEFAULT_FILTERS: InvoiceFilters = {
  ...NO_EXCLUSIONS,
  dateFrom: "",
  dateTo: "",
  merchantId: "",
  country: "",
  behind: "",
  category: "",
  status: "",
  q: "",
  sort: "date",
  order: "desc",
  page: 1,
};

export type InvoiceRow = {
  /** "document": a document that stopped before an invoice was made (S-34.6); `id` is its id. */
  kind: "invoice" | "document";
  id: string;
  documentId: string;
  date: string | null;
  merchant: string | null;
  country: string | null;
  category: string | null;
  currency: string | null;
  grandTotal: string | null; // a decimal string, never a float
  grandTotalAed: string | null; // null when there's no rate for the currency yet
  /** In the page's display currency, worked out by the API for display only (S-12.3). */
  grandTotalDisplay: string | null;
  status: string;
  source: string;
  invoiceNo: string | null;
  docKind: string | null;
  /** False for an order screenshot replaced by its invoice (S-18.1) or a payment proof linked to
   * the invoice it paid (S-18.2): not counted in spending. */
  countsInTotals: boolean;
  /** Stopped documents only: the email's sender or the filename, and the email's subject. */
  label: string | null;
  labelNote: string | null;
};

export type InvoicePage = {
  items: InvoiceRow[];
  total: number;
  needsReviewCount: number;
  /** The user's display currency (S-12.3); "AED" unless they chose another. */
  displayCurrency: string;
  /** With `behind`: the name of the category, merchant or account the row names by id. */
  behindName: string | null;
  /** With `behind`: the bank and card rows the row also adds up; null while viewing as a user. */
  bankRows: number | null;
};

export type InvoiceFacets = {
  merchants: { id: string; name: string }[];
  countries: string[];
  categories: string[];
};

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);
const record = (value: unknown): Record<string, unknown> =>
  value !== null && typeof value === "object" ? (value as Record<string, unknown>) : {};
const count = (value: unknown): number =>
  typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : 0;

/** Filters from the page URL; anything missing or invalid takes its default. */
export function filtersFromParams(params: URLSearchParams): InvoiceFilters {
  const date = (key: string) => {
    const value = params.get(key) ?? "";
    return ISO_DATE.test(value) ? value : "";
  };
  const sort = params.get("sort") ?? "";
  const page = Number.parseInt(params.get("page") ?? "", 10);
  const behind = cleanSelector(params.get("behind"));
  return {
    // The Overview's exclusions only go with the row they were carried with.
    ...(behind ? exclusionsFromParams(params) : NO_EXCLUSIONS),
    behind,
    dateFrom: date("from"),
    dateTo: date("to"),
    merchantId: params.get("merchant") ?? "",
    country: params.get("country") ?? "",
    category: params.get("category") ?? "",
    status: params.get("status") ?? "",
    q: params.get("q") ?? "",
    sort: (SORT_KEYS as readonly string[]).includes(sort) ? (sort as SortKey) : "date",
    order: params.get("order") === "asc" ? "asc" : "desc",
    page: Number.isFinite(page) && page > 1 ? page : 1,
  };
}

/** The page URL's query for `filters`, leaving out defaults so a clean list has a clean URL. */
export function filtersToParams(filters: InvoiceFilters): URLSearchParams {
  const params = new URLSearchParams();
  const put = (key: string, value: string) => {
    if (value) params.set(key, value);
  };
  put("from", filters.dateFrom);
  put("to", filters.dateTo);
  put("merchant", filters.merchantId);
  put("country", filters.country);
  put("category", filters.category);
  put("status", filters.status);
  put("q", filters.q.trim());
  if (filters.behind) {
    params.set("behind", filters.behind);
    appendExclusionParams(params, filters);
  }
  // A chosen sort names both its column and its direction (S-34.13); the default, none.
  if (filters.sort !== DEFAULT_FILTERS.sort || filters.order !== DEFAULT_FILTERS.order) {
    params.set("sort", filters.sort);
    params.set("order", filters.order);
  }
  if (filters.page > 1) params.set("page", String(filters.page));
  return params;
}

/** The `GET /invoices` path for `filters`. */
export function invoiceListPath(filters: InvoiceFilters): string {
  const params = new URLSearchParams();
  const put = (key: string, value: string) => {
    if (value) params.set(key, value);
  };
  put("date_from", filters.dateFrom);
  put("date_to", filters.dateTo);
  put("merchant_id", filters.merchantId);
  put("country", filters.country);
  put("category", filters.category);
  put("status", filters.status);
  put("q", filters.q.trim());
  if (filters.behind) {
    params.set("behind", filters.behind);
    appendExclusions(params, filters);
  }
  params.set("sort", filters.sort);
  params.set("order", filters.order);
  params.set("limit", String(PAGE_SIZE));
  params.set("offset", String((filters.page - 1) * PAGE_SIZE));
  return `/invoices?${params.toString()}`;
}

/** True when any filter or search narrows the list. */
export function isFiltered(filters: InvoiceFilters): boolean {
  return Boolean(
    filters.dateFrom ||
    filters.dateTo ||
    filters.merchantId ||
    filters.country ||
    filters.category ||
    filters.status ||
    filters.behind ||
    hasExclusions(filters) ||
    filters.q.trim(),
  );
}

/** Clearing the Overview row's chip: the row and the exclusions carried with it go. */
export function withoutBehind(filters: InvoiceFilters): InvoiceFilters {
  return withFilter(filters, { ...NO_EXCLUSIONS, behind: "" });
}

/** A filter change goes back to page 1; paging keeps everything else. */
export function withFilter(
  filters: InvoiceFilters,
  change: Partial<InvoiceFilters>,
): InvoiceFilters {
  return { ...filters, page: 1, ...change };
}

/** Clicking a column header (S-34.13): a new column sorts ascending, the same one then reverses,
 * and a third click goes back to the default order, newest first. */
export function nextSort(filters: InvoiceFilters, key: SortKey): InvoiceFilters {
  const isDefault =
    filters.sort === DEFAULT_FILTERS.sort && filters.order === DEFAULT_FILTERS.order;
  const next = nextSortState(isDefault ? null : { key: filters.sort, order: filters.order }, key);
  return {
    ...filters,
    sort: next?.key ?? DEFAULT_FILTERS.sort,
    order: next?.order ?? DEFAULT_FILTERS.order,
    page: 1,
  };
}

/** The sorts offered on a phone (S-35.7), where there are no column headers to click. */
export const SORT_CHOICES = [
  { value: "date:desc", label: "Newest first" },
  { value: "date:asc", label: "Oldest first" },
  { value: "total:desc", label: "Highest total" },
  { value: "total:asc", label: "Lowest total" },
  { value: "merchant:asc", label: "Merchant A to Z" },
  { value: "status:asc", label: "Status" },
] as const;

/** The phone sort choice for the list's sort; "" when a header sorted by something not offered. */
export function sortChoice(filters: Pick<InvoiceFilters, "sort" | "order">): string {
  const value = `${filters.sort}:${filters.order}`;
  return SORT_CHOICES.some((c) => c.value === value) ? value : "";
}

/** The list sorted by a phone sort choice, from page 1. An unknown choice keeps the list as is. */
export function withSortChoice(filters: InvoiceFilters, value: string): InvoiceFilters {
  const choice = SORT_CHOICES.find((c) => c.value === value);
  if (!choice) return filters;
  const [sort, order] = choice.value.split(":") as [SortKey, SortOrder];
  return { ...filters, sort, order, page: 1 };
}

export function pageCount(total: number): number {
  return Math.max(1, Math.ceil(total / PAGE_SIZE));
}

/** `GET /invoices` → rows, total and the needs-review count; rows that don't fit are dropped. */
export function parseInvoicePage(body: unknown): InvoicePage {
  const b = record(body);
  const items = Array.isArray(b.items) ? b.items : [];
  return {
    items: items.flatMap((row: unknown): InvoiceRow[] => {
      const r = record(row);
      const id = text(r.id);
      if (!id) return [];
      return [
        {
          kind: r.kind === "document" ? "document" : "invoice",
          id,
          documentId: text(r.document_id) ?? "",
          date: text(r.date),
          merchant: text(r.merchant),
          country: text(r.country),
          category: text(r.category),
          currency: text(r.currency),
          grandTotal: text(r.grand_total),
          grandTotalAed: text(r.grand_total_aed),
          grandTotalDisplay: text(r.grand_total_display),
          status: text(r.status) ?? "processed",
          source: text(r.source) ?? "",
          invoiceNo: text(r.invoice_no),
          docKind: text(r.doc_kind),
          countsInTotals: r.counts_in_totals !== false,
          label: text(r.label),
          labelNote: text(r.label_note),
        },
      ];
    }),
    total: count(b.total),
    needsReviewCount: count(b.needs_review_count),
    displayCurrency: text(b.display_currency) ?? "AED",
    behindName: text(b.behind_name),
    bankRows: typeof b.bank_rows === "number" ? count(b.bank_rows) : null,
  };
}

/** `GET /invoices/facets` → the filter menus' options. */
export function parseFacets(body: unknown): InvoiceFacets {
  const b = record(body);
  const strings = (value: unknown) =>
    Array.isArray(value) ? value.filter((v): v is string => typeof v === "string" && !!v) : [];
  const merchants = Array.isArray(b.merchants) ? b.merchants : [];
  return {
    merchants: merchants.flatMap((m: unknown) => {
      const r = record(m);
      const id = text(r.id);
      const name = text(r.name);
      return id && name ? [{ id, name }] : [];
    }),
    countries: strings(b.countries),
    categories: strings(b.categories),
  };
}

/** "1234.5" in AED → "AED 1,234.50". Works on the decimal string, so no float rounding. */
export function formatMoney(amount: string | null, currency: string | null): string {
  if (amount === null) return "—";
  const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(amount.trim());
  if (!match) return currency ? `${currency} ${amount}` : amount;
  const [, sign, whole, fraction = ""] = match;
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const cents = fraction.padEnd(2, "0").slice(0, 2);
  const value = `${sign}${grouped}.${cents}`;
  return currency ? `${currency} ${value}` : value;
}

const SYMBOLS: Record<string, string> = { INR: "₹", USD: "$", EUR: "€", GBP: "£" };

/** The original amount, short: "₹4,799" (no ".00"), "₹4,799.50", "SAR 120". */
export function formatOriginal(amount: string | null, currency: string | null): string {
  const symbol = currency ? SYMBOLS[currency] : undefined;
  const value = formatMoney(amount, symbol ? null : currency).replace(/\.00$/, "");
  return symbol && amount !== null ? value.replace(/^(-?)/, `$1${symbol}`) : value;
}

/** The total in the user's display currency, for display only (S-12.3). */
export type DisplayTotal = { currency: string; amount: string | null };

/** AED first, the original next to it: "AED 210.45 · ₹4,799". An AED invoice shows once; with no
 * AED amount yet (no rate) only the original shows.
 *
 * With a display currency other than AED (S-12.3), that amount comes first and the original next
 * to it ("₹457.89 · AED 21.00"); an invoice already in that currency shows its AED amount next to
 * it instead ("₹4,799 · AED 210.45"). Without a rate for the display currency, it reads as in AED. */
export function formatTotal(
  amount: string | null,
  currency: string | null,
  aed: string | null,
  display?: DisplayTotal,
): string {
  if (amount === null) return "—";
  if (display && display.currency !== "AED" && display.amount !== null) {
    const shown = formatOriginal(display.amount, display.currency);
    if (currency !== display.currency) {
      const original =
        currency === "AED" ? formatMoney(amount, "AED") : formatOriginal(amount, currency);
      return `${shown} · ${original}`;
    }
    return aed === null ? shown : `${shown} · ${formatMoney(aed, "AED")}`;
  }
  if (currency === "AED") return formatMoney(amount, "AED");
  if (aed === null) return formatMoney(amount, currency);
  return `${formatMoney(aed, "AED")} · ${formatOriginal(amount, currency)}`;
}

/** "0.044123456789" → "0.044123": a rate for display, cut (not rounded) to 6 decimals. */
export function formatRate(rate: string): string {
  const match = /^(\d+)(?:\.(\d+))?$/.exec(rate.trim());
  if (!match) return rate;
  const fraction = (match[2] ?? "").slice(0, 6).replace(/0+$/, "");
  return fraction ? `${match[1]}.${fraction}` : match[1];
}

/** "2026-03-01" → "1 Mar 2026", read as a calendar date (no time zone shift). */
export function formatInvoiceDate(date: string | null): string {
  if (!date || !ISO_DATE.test(date)) return "—";
  const [year, month, day] = date.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day)).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}

const SOURCE_LABELS: Record<string, string> = {
  upload: "Upload",
  gmail: "Gmail",
  phone: "Phone",
  share: "Shared",
  shortcut: "Shortcut",
};

export function sourceLabel(source: string): string {
  return SOURCE_LABELS[source] ?? (source ? source[0].toUpperCase() + source.slice(1) : "—");
}

/** "home_improvement" → "Home improvement". */
export function categoryLabel(category: string | null): string {
  if (!category) return "—";
  const words = category.replace(/[_-]+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : "—";
}

// --- Selecting rows and acting on them (S-34.6) ---

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** "3 invoices" under the list, or "3 documents" when filtered to a stopped status. */
export function countLabel(total: number, status: string): string {
  const stopped = (STOPPED_STATUSES as readonly string[]).includes(status);
  return plural(total, stopped ? "document" : "invoice");
}

/** What a row is called: the merchant, a stopped document's label, or "Unknown merchant". */
export function rowTitle(row: Pick<InvoiceRow, "kind" | "merchant" | "label">): string {
  if (row.kind === "document") return row.label ?? "Untitled document";
  return row.merchant ?? "Unknown merchant";
}

/** `selected` with `id` ticked or unticked. */
export function toggled(selected: ReadonlySet<string>, id: string, on: boolean): Set<string> {
  const next = new Set(selected);
  if (on) next.add(id);
  else next.delete(id);
  return next;
}

/** True when every row shown is ticked (and there is at least one). */
export function allSelected(rows: readonly { id: string }[], selected: ReadonlySet<string>) {
  return rows.length > 0 && rows.every((r) => selected.has(r.id));
}

/** The rows ticked, in the order shown; ticks for rows no longer shown are dropped. */
export function selectedRows<T extends { id: string }>(
  rows: readonly T[],
  selected: ReadonlySet<string>,
): T[] {
  return rows.filter((r) => selected.has(r.id));
}

/** The ticked invoices waiting for review: the ones "Approve as is" applies to. */
export function approvable(rows: readonly InvoiceRow[]): InvoiceRow[] {
  return rows.filter((r) => r.kind === "invoice" && r.status === "needs_review");
}

/** The question asked before deleting the ticked rows. */
export function bulkDeleteQuestion(count: number): string {
  return count === 1
    ? "Delete this document and its file? It stops counting in your spending. This can't be undone."
    : `Delete ${count} documents and their files? They stop counting in your spending. This can't be undone.`;
}

/** The notice after a delete: `POST /documents/delete` answers `{deleted, missing}`. */
export function deletedNotice(deleted: number, missing: number): string {
  const done = `Deleted ${plural(deleted, "document")}.`;
  return missing > 0 ? `${done} ${plural(missing, "was", "were")} already gone.` : done;
}

/** The notice after approving: how many were approved and how many had left review meanwhile. */
export function approvedNotice(approved: number, skipped: number, failed: number): string {
  const parts = [`Approved ${plural(approved, "invoice")}.`];
  if (skipped > 0) parts.push(`${plural(skipped, "was", "were")} no longer waiting for review.`);
  if (failed > 0) parts.push(`${failed} couldn't be approved. Try again.`);
  return parts.join(" ");
}
