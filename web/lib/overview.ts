// The Overview tab (S-14.2): filters kept in the URL, the API query, and parsing its answer.

import { formatMoney, formatOriginal } from "@/lib/invoices";

export type OverviewFilters = {
  dateFrom: string; // YYYY-MM-DD or "" (the API's default: the last 12 months)
  dateTo: string;
  country: string;
  categoryId: string; // the category drilled into, or "" for the top level
};

export const DEFAULT_OVERVIEW_FILTERS: OverviewFilters = {
  dateFrom: "",
  dateTo: "",
  country: "",
  categoryId: "",
};

/** An amount in AED and in the display currency (null when there's no rate for it). */
export type Amount = { aed: string; display: string | null };

export type Overview = {
  dateFrom: string;
  dateTo: string;
  displayCurrency: string;
  cards: { thisMonth: Amount; yearToDate: Amount; inRange: Amount; purchaseCount: number };
  trend: { month: string; amount: Amount }[];
  categories: {
    parent: { id: string; name: string } | null;
    items: {
      id: string | null;
      name: string | null;
      hasChildren: boolean;
      amount: Amount;
      // Cash withdrawn and not matched by cash receipts (S-27.4), top level only.
      cashUnaccounted: boolean;
    }[];
  };
  merchants: { id: string | null; name: string | null; country: string | null; amount: Amount }[];
  countries: { country: string | null; amount: Amount }[];
  // Purchases (S-29.1): invoices, and statement rows, which have no invoice to open.
  recent: {
    id: string;
    kind: "invoice" | "statement";
    invoiceId: string | null;
    date: string;
    merchant: string | null;
    currency: string | null;
    grandTotal: string | null;
    grandTotalAed: string;
    grandTotalDisplay: string | null;
  }[];
  alerts: {
    needsReview: number;
    possibleDuplicates: number;
    notConverted: number;
    /** Charges with a suggested invoice, both still counted (REVIEW.md H5). */
    possibleDoubleCounts: number;
  };
};

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
const KEYS: [keyof OverviewFilters, string][] = [
  ["dateFrom", "from"],
  ["dateTo", "to"],
  ["country", "country"],
  ["categoryId", "category"],
];

export function overviewFiltersFromParams(params: URLSearchParams): OverviewFilters {
  const value = (name: string) => params.get(name)?.trim() ?? "";
  const date = (name: string) => (ISO_DATE.test(value(name)) ? value(name) : "");
  return {
    dateFrom: date("from"),
    dateTo: date("to"),
    country: value("country").toUpperCase(),
    categoryId: value("category"),
  };
}

/** The page's own URL query: only the filters that are set. */
export function overviewFiltersToParams(filters: OverviewFilters): URLSearchParams {
  const params = new URLSearchParams();
  for (const [key, name] of KEYS) if (filters[key]) params.set(name, filters[key]);
  return params;
}

export function overviewPath(filters: OverviewFilters): string {
  const params = new URLSearchParams();
  if (filters.dateFrom) params.set("date_from", filters.dateFrom);
  if (filters.dateTo) params.set("date_to", filters.dateTo);
  if (filters.country) params.set("country", filters.country);
  if (filters.categoryId) params.set("category_id", filters.categoryId);
  const query = params.toString();
  return query ? `/overview?${query}` : "/overview";
}

// --- Parsing: amounts stay decimal strings, never floats ---

type Json = Record<string, unknown>;

const obj = (v: unknown): Json => (v && typeof v === "object" ? (v as Json) : {});
const str = (v: unknown): string | null =>
  typeof v === "string" ? v : typeof v === "number" ? String(v) : null;
const num = (v: unknown): number => (typeof v === "number" ? v : 0);
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);

function amount(v: unknown): Amount {
  const a = obj(v);
  return { aed: str(a.aed) ?? "0.00", display: str(a.display) };
}

export function parseOverview(body: unknown): Overview {
  const b = obj(body);
  const cards = obj(b.cards);
  const categories = obj(b.categories);
  const parent = obj(categories.parent);
  const alerts = obj(b.alerts);
  return {
    dateFrom: str(b.date_from) ?? "",
    dateTo: str(b.date_to) ?? "",
    displayCurrency: str(b.display_currency) ?? "AED",
    cards: {
      thisMonth: amount(cards.this_month),
      yearToDate: amount(cards.year_to_date),
      inRange: amount(cards.in_range),
      purchaseCount: num(cards.purchase_count),
    },
    trend: list(b.trend).map((p) => ({
      month: str(obj(p).month) ?? "",
      amount: amount(obj(p).amount),
    })),
    categories: {
      parent:
        str(parent.id) && str(parent.name)
          ? { id: str(parent.id) as string, name: str(parent.name) as string }
          : null,
      items: list(categories.items).map((i) => {
        const item = obj(i);
        return {
          id: str(item.id),
          name: str(item.name),
          hasChildren: item.has_children === true,
          amount: amount(item.amount),
          cashUnaccounted: item.cash_unaccounted === true,
        };
      }),
    },
    merchants: list(b.merchants).map((m) => {
      const item = obj(m);
      return {
        id: str(item.id),
        name: str(item.name),
        country: str(item.country),
        amount: amount(item.amount),
      };
    }),
    countries: list(b.countries).map((c) => ({
      country: str(obj(c).country),
      amount: amount(obj(c).amount),
    })),
    recent: list(b.recent).map((r) => {
      const row = obj(r);
      return {
        id: str(row.id) ?? "",
        kind: row.kind === "statement" ? "statement" : "invoice",
        invoiceId: str(row.invoice_id),
        date: str(row.date) ?? "",
        merchant: str(row.merchant),
        currency: str(row.currency),
        grandTotal: str(row.grand_total),
        grandTotalAed: str(row.grand_total_aed) ?? "0.00",
        grandTotalDisplay: str(row.grand_total_display),
      };
    }),
    alerts: {
      needsReview: num(alerts.needs_review),
      possibleDuplicates: num(alerts.possible_duplicates),
      notConverted: num(alerts.not_converted),
      possibleDoubleCounts: num(alerts.possible_double_counts),
    },
  };
}

// --- Display ---

/** The amount to show: in the display currency when there's a rate, otherwise in AED. */
export function shownAmount(value: Amount, displayCurrency: string): string {
  if (displayCurrency !== "AED" && value.display !== null) {
    return formatOriginal(value.display, displayCurrency);
  }
  return formatMoney(value.aed, "AED");
}

/** The number a chart plots: the shown amount as a number. Display only; sums stay server-side. */
export function chartValue(value: Amount, displayCurrency: string): number {
  const shown = displayCurrency !== "AED" && value.display !== null ? value.display : value.aed;
  return Number(shown);
}

const SHORT_MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
] as const;

/** "2026-03-01" → "Mar 26", for a chart axis. Always three letters (en-GB says "Sept"). */
export function monthLabel(month: string): string {
  if (!ISO_DATE.test(month)) return month;
  const [year, m] = month.split("-").map(Number);
  const name = SHORT_MONTHS[m - 1];
  return name ? `${name} ${String(year).slice(2)}` : month;
}

/** Labels for the breakdowns; a missing value reads as "Unknown" or "Uncategorised". */
export function merchantLabel(
  name: string | null,
  country: string | null,
  all: Overview["merchants"],
): string {
  if (!name) return "Unknown merchant";
  const twin = all.some((m) => m.name === name && m.country !== country);
  return twin && country ? `${name} (${country})` : name;
}

export function categoryName(name: string | null, cashUnaccounted = false): string {
  if (cashUnaccounted) return "Cash (unaccounted)";
  return name ?? "Uncategorised";
}

/** A category row's list key: its ID, or what stands in for one. */
export function categoryKey(item: { id: string | null; cashUnaccounted: boolean }): string {
  if (item.cashUnaccounted) return "cash-unaccounted";
  return item.id ?? "uncategorised";
}

const SHORT_NAMES: Record<string, string> = { AE: "UAE" };

/** "IN" → "India", "AE" → "UAE"; null → "Unknown". */
export function countryLabel(country: string | null): string {
  if (!country) return "Unknown";
  if (SHORT_NAMES[country]) return SHORT_NAMES[country];
  try {
    return new Intl.DisplayNames(["en"], { type: "region" }).of(country) ?? country;
  } catch {
    return country;
  }
}
