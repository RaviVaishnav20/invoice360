// What is behind an Overview row (S-34.9): each row links to the invoices, or the bank and card
// rows, its amount adds up, keeping the Overview's range, country and exclusions. Insights links
// its category changes and heatmap cells the same way (S-34.17). The API works
// the lists out from the same lines the Overview sums (`GET /invoices?behind=…`,
// `GET /transactions?behind=…`); this file only names rows and builds links and labels.

import { appendExclusionParams, type Exclusions } from "@/lib/exclusions";

const INVOICES_HREF = "/invoices";
const TRANSACTIONS_HREF = "/accounts/transactions";

/** How many invoices and bank and card rows are behind a row's amount. */
export type RowCounts = { invoices: number; bankRows: number };

const count = (v: unknown): number =>
  typeof v === "number" && Number.isInteger(v) && v >= 0 ? v : 0;

export function parseRowCounts(item: Record<string, unknown>): RowCounts {
  return { invoices: count(item.invoices), bankRows: count(item.bank_rows) };
}

// --- Selectors: `<kind>:<value>`, as the API's `behind` parameter takes them ---

/** A Categories row. Drilled into a category, its own row (`id === parentId`) is the spend sitting
 * on it, not its sub-categories. */
export function categorySelector(
  item: { id: string | null; cashUnaccounted: boolean },
  parentId: string | null,
): string {
  if (item.cashUnaccounted) return "category:cash";
  if (!item.id) return "category:none";
  return item.id === parentId ? `category:${item.id}:own` : `category:${item.id}`;
}

export function merchantSelector(item: { id: string | null; name: string | null }): string {
  if (item.id) return `merchant:${item.id}`;
  return item.name ? `merchant:name:${item.name}` : "merchant:unknown";
}

export function countrySelector(country: string | null): string {
  return `country:${country ?? "unknown"}`;
}

/** A cell of the Insights heatmap (S-34.17): ISO weekday (Monday is 1) and part of the month. */
export function slotSelector(weekday: number, part: number): string {
  return `when:${weekday}:${part}`;
}

const WEEKDAYS = [
  "Mondays",
  "Tuesdays",
  "Wednesdays",
  "Thursdays",
  "Fridays",
  "Saturdays",
  "Sundays",
];
/** The parts of the month the heatmap splits it into: days 1-7, 8-14, 15-21, 22 to the end. */
export const MONTH_PARTS = ["1–7", "8–14", "15–21", "22–31"] as const;

/** "Fridays, days 8–14"; null for a cell that doesn't exist. */
export function slotLabel(weekday: number, part: number): string | null {
  const day = WEEKDAYS[weekday - 1];
  const days = MONTH_PARTS[part - 1];
  return day && days ? `${day}, days ${days}` : null;
}

/** A "Paid from" row: an account's id, "cash" or "unlinked". */
export function accountSelector(key: string): string {
  return `account:${key}`;
}

// --- Links ---

/** The Overview's range (as the API answered it), country and exclusions. */
export type BehindContext = Exclusions & { dateFrom: string; dateTo: string; country: string };

function query(selector: string, context: BehindContext): string {
  const params = new URLSearchParams({ behind: selector });
  if (context.dateFrom) params.set("from", context.dateFrom);
  if (context.dateTo) params.set("to", context.dateTo);
  if (context.country) params.set("country", context.country);
  appendExclusionParams(params, context);
  return params.toString();
}

export function invoicesHref(selector: string, context: BehindContext): string {
  return `${INVOICES_HREF}?${query(selector, context)}`;
}

export function transactionsHref(selector: string, context: BehindContext): string {
  return `${TRANSACTIONS_HREF}?${query(selector, context)}`;
}

/** Where a row leads: its invoices (a mixed row's list also links to its bank rows), else its
 * bank and card rows. While viewing as a user there is no Transactions tab (§13). Null when
 * nothing is behind it. */
export function behindHref(
  selector: string,
  counts: RowCounts,
  context: BehindContext,
  viewing: boolean,
): string | null {
  if (counts.invoices > 0) return invoicesHref(selector, context);
  if (counts.bankRows > 0 && !viewing) return transactionsHref(selector, context);
  return null;
}

const FIXABLE = new Set([
  "merchant:unknown",
  "category:none",
  "country:unknown",
  "account:unlinked",
]);

/** "12 to fix" on a row of what is missing (an unknown merchant, uncategorised, an unknown
 * country, not linked to an account): everything its link opens. "No statement yet"
 * (`account:awaiting`, S-35.8) isn't: its statement hasn't come, so nothing is wrong. Null for other rows, and while
 * viewing as a user, who can't fix anything. */
export function fixLabel(selector: string, counts: RowCounts, viewing: boolean): string | null {
  const total = counts.invoices + counts.bankRows;
  if (viewing || !FIXABLE.has(selector) || total === 0) return null;
  return `${total} to fix`;
}

// --- The lists' chip ---

/** A `behind` value from a page URL: the kinds the Overview has, or an Insights heatmap cell,
 * else "". */
export function cleanSelector(value: string | null): string {
  const selector = (value ?? "").trim();
  return /^(category|merchant|country|account):.+/.test(selector) ||
    /^when:[1-7]:[1-4]$/.test(selector)
    ? selector
    : "";
}

/** "Merchant: Unknown", "Category: Groceries", "Country: India", "Paid from: Cash". `name` is
 * what the API gave for a row named by id (a category, a merchant, an account). */
export function behindLabel(selector: string, name: string | null): string {
  const [kind, ...rest] = selector.split(":");
  const value = rest.join(":");
  switch (kind) {
    case "category":
      if (value === "none") return "Category: Uncategorised";
      if (value === "cash") return "Category: Cash (unaccounted)";
      return `Category: ${name ?? "Unknown"}`;
    case "merchant":
      if (value === "unknown") return "Merchant: Unknown";
      if (value.startsWith("name:")) return `Merchant: ${value.slice(5)}`;
      return `Merchant: ${name ?? "Unknown"}`;
    case "country":
      return `Country: ${countryLabel(value === "unknown" ? null : value)}`;
    case "when": {
      const [weekday, part] = value.split(":").map(Number);
      return `When: ${slotLabel(weekday, part) ?? value}`;
    }
    case "account":
      if (value === "cash") return "Paid from: Cash";
      if (value === "unlinked") return "Paid from: Not linked to an account";
      if (value === "awaiting") return "Paid from: No statement yet";
      return `Paid from: ${name ?? "Unknown account"}`;
    default:
      return selector;
  }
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
