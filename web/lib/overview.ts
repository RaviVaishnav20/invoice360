// The Overview tab (S-14.2): filters kept in the URL, the API query, and parsing its answer.

import { formatMoney, formatOriginal } from "@/lib/invoices";

/** What the Overview leaves out (S-34.4). Each list holds what is left out, so anything new
 * (an account added later, a new category) counts until it's left out. */
export type Exclusions = {
  excludeTransfers: boolean; // money sent to others, wallet top-ups and transfer costs
  excludeAccounts: string[]; // account ids, "cash" or "unlinked" (the "Paid from" keys)
  excludeCategories: string[]; // category ids, "none" (uncategorised) or "cash" (unaccounted)
  excludeMerchants: string[]; // merchant ids, or "name:<printed name>"
};

export type OverviewFilters = Exclusions & {
  dateFrom: string; // YYYY-MM-DD or "" (the API's default: the last 12 months)
  dateTo: string;
  country: string;
  categoryId: string; // the category drilled into, or "" for the top level
};

export const NO_EXCLUSIONS: Exclusions = {
  excludeTransfers: false,
  excludeAccounts: [],
  excludeCategories: [],
  excludeMerchants: [],
};

export const DEFAULT_OVERVIEW_FILTERS: OverviewFilters = {
  dateFrom: "",
  dateTo: "",
  country: "",
  categoryId: "",
  ...NO_EXCLUSIONS,
};

/** Whether anything is left out. */
export function hasExclusions(filters: Exclusions): boolean {
  return (
    filters.excludeTransfers ||
    filters.excludeAccounts.length > 0 ||
    filters.excludeCategories.length > 0 ||
    filters.excludeMerchants.length > 0
  );
}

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
const KEYS: ["dateFrom" | "dateTo" | "country" | "categoryId", string][] = [
  ["dateFrom", "from"],
  ["dateTo", "to"],
  ["country", "country"],
  ["categoryId", "category"],
];

// The page's URL names for the exclusions, and the API's.
const PAGE_LISTS: [keyof Omit<Exclusions, "excludeTransfers">, string, string][] = [
  ["excludeAccounts", "no-account", "exclude_account"],
  ["excludeCategories", "no-category", "exclude_category"],
  ["excludeMerchants", "no-merchant", "exclude_merchant"],
];

/** Distinct, non-empty values in their first order. */
function distinct(values: string[]): string[] {
  return [...new Set(values.map((v) => v.trim()).filter(Boolean))];
}

export function overviewFiltersFromParams(params: URLSearchParams): OverviewFilters {
  const value = (name: string) => params.get(name)?.trim() ?? "";
  const date = (name: string) => (ISO_DATE.test(value(name)) ? value(name) : "");
  return {
    dateFrom: date("from"),
    dateTo: date("to"),
    country: value("country").toUpperCase(),
    categoryId: value("category"),
    excludeTransfers: value("no-transfers") === "1",
    excludeAccounts: distinct(params.getAll("no-account")),
    excludeCategories: distinct(params.getAll("no-category")),
    excludeMerchants: distinct(params.getAll("no-merchant")),
  };
}

/** The page's own URL query: only the filters that are set. */
export function overviewFiltersToParams(filters: OverviewFilters): URLSearchParams {
  const params = new URLSearchParams();
  for (const [key, name] of KEYS) if (filters[key]) params.set(name, filters[key]);
  if (filters.excludeTransfers) params.set("no-transfers", "1");
  for (const [key, name] of PAGE_LISTS) for (const v of filters[key]) params.append(name, v);
  return params;
}

/** Adds the API's `exclude_*` parameters for what is left out. */
export function appendExclusions(params: URLSearchParams, filters: Exclusions): void {
  if (filters.excludeTransfers) params.set("exclude_transfers", "true");
  for (const [key, , api] of PAGE_LISTS) for (const v of filters[key]) params.append(api, v);
}

export function overviewPath(filters: OverviewFilters): string {
  const params = new URLSearchParams();
  if (filters.dateFrom) params.set("date_from", filters.dateFrom);
  if (filters.dateTo) params.set("date_to", filters.dateTo);
  if (filters.country) params.set("country", filters.country);
  if (filters.categoryId) params.set("category_id", filters.categoryId);
  appendExclusions(params, filters);
  const query = params.toString();
  return query ? `/overview?${query}` : "/overview";
}

/** What the filters can leave out, for the range and country shown. */
export function overviewOptionsPath(filters: OverviewFilters): string {
  const params = new URLSearchParams();
  if (filters.dateFrom) params.set("date_from", filters.dateFrom);
  if (filters.dateTo) params.set("date_to", filters.dateTo);
  if (filters.country) params.set("country", filters.country);
  const query = params.toString();
  return query ? `/overview/options?${query}` : "/overview/options";
}

export type OverviewOptions = {
  categories: { id: string; parentId: string | null; name: string }[];
  merchants: { key: string; name: string | null; country: string | null; amount: Amount }[];
  /** Null while viewing as a user: accounts aren't the admin's to see. */
  accounts: { key: string; name: string; accountType: string | null }[] | null;
};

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

export function parseOverviewOptions(body: unknown): OverviewOptions {
  const b = obj(body);
  return {
    categories: list(b.categories).map((c) => ({
      id: str(obj(c).id) ?? "",
      parentId: str(obj(c).parent_id),
      name: str(obj(c).name) ?? "",
    })),
    merchants: list(b.merchants).map((m) => ({
      key: str(obj(m).key) ?? "",
      name: str(obj(m).name),
      country: str(obj(m).country),
      amount: amount(obj(m).amount),
    })),
    accounts: Array.isArray(b.accounts)
      ? b.accounts.map((a) => ({
          key: str(obj(a).key) ?? "",
          name: str(obj(a).name) ?? "",
          accountType: str(obj(a).account_type),
        }))
      : null,
  };
}

/** The categories as a tree, in order: each top-level category followed by its children, with
 * their depth (0 or more). Children whose parent is missing show at the top level. */
export function categoryTree(
  categories: OverviewOptions["categories"],
): { id: string; name: string; depth: number }[] {
  const ids = new Set(categories.map((c) => c.id));
  const children = new Map<string | null, OverviewOptions["categories"]>();
  for (const c of categories) {
    const parent = c.parentId && ids.has(c.parentId) ? c.parentId : null;
    children.set(parent, [...(children.get(parent) ?? []), c]);
  }
  const out: { id: string; name: string; depth: number }[] = [];
  const seen = new Set<string>();
  const walk = (parent: string | null, depth: number) => {
    for (const c of children.get(parent) ?? []) {
      if (seen.has(c.id)) continue;
      seen.add(c.id);
      out.push({ id: c.id, name: c.name, depth });
      walk(c.id, depth + 1);
    }
  };
  walk(null, 0);
  return out;
}

/** A category and every category under it. */
export function withDescendants(id: string, categories: OverviewOptions["categories"]): string[] {
  const out = [id];
  for (let i = 0; i < out.length; i++) {
    for (const c of categories) if (c.parentId === out[i] && !out.includes(c.id)) out.push(c.id);
  }
  return out;
}

/** "2 categories left out", one per kind of filter in use. */
export function exclusionSummary(filters: Exclusions): string[] {
  const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many} left out`;
  const out: string[] = [];
  if (filters.excludeTransfers) out.push("Transfers left out");
  if (filters.excludeAccounts.length)
    out.push(count(filters.excludeAccounts.length, "account", "accounts"));
  if (filters.excludeCategories.length)
    out.push(count(filters.excludeCategories.length, "category", "categories"));
  if (filters.excludeMerchants.length)
    out.push(count(filters.excludeMerchants.length, "merchant", "merchants"));
  return out;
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
