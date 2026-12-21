// Insights (S-23.1): dining, top merchants and platforms. The date range lives in the URL, and
// every sum is worked out by the API; amounts stay decimal strings, never floats.

import { formatMoney, formatOriginal } from "@/lib/invoices";
import type { Amount } from "@/lib/overview";

export const DINING_PATH = "/insights/dining";
export const MERCHANTS_PATH = "/insights/merchants";

export type InsightsRange = {
  dateFrom: string; // YYYY-MM-DD or "" (the API's default: the last 12 months)
  dateTo: string;
};

export const DEFAULT_INSIGHTS_RANGE: InsightsRange = { dateFrom: "", dateTo: "" };

/** Spend, how many visits (or orders) made it, and the average per visit (null with none). */
export type Tally = { spend: Amount; visits: number; average: Amount | null };

export type Dining = Tally & {
  dateFrom: string;
  dateTo: string;
  displayCurrency: string;
  tips: Amount;
  serviceCharges: Amount;
  months: (Tally & { month: string })[];
};

export type MerchantRow = Tally & {
  id: string;
  name: string;
  country: string | null;
  platform: string | null;
  lastVisit: string | null;
};

export type PlatformCountry = Tally & {
  country: string | null;
  currency: string | null; // the one currency its invoices are in; null when mixed
  original: string | null; // spend as printed, in `currency`
};

export type Platform = Tally & { name: string; countries: PlatformCountry[] };

export type Merchants = {
  dateFrom: string;
  dateTo: string;
  displayCurrency: string;
  merchants: MerchantRow[];
  platforms: Platform[];
};

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

export function insightsRangeFromParams(params: URLSearchParams): InsightsRange {
  const date = (name: string) => {
    const value = params.get(name)?.trim() ?? "";
    return ISO_DATE.test(value) ? value : "";
  };
  return { dateFrom: date("from"), dateTo: date("to") };
}

/** The page's own URL query: only the dates that are set. */
export function insightsRangeToParams(range: InsightsRange): URLSearchParams {
  const params = new URLSearchParams();
  if (range.dateFrom) params.set("from", range.dateFrom);
  if (range.dateTo) params.set("to", range.dateTo);
  return params;
}

/** An Insights API path with the range's dates, if set. */
export function insightsPath(base: string, range: InsightsRange): string {
  const params = new URLSearchParams();
  if (range.dateFrom) params.set("date_from", range.dateFrom);
  if (range.dateTo) params.set("date_to", range.dateTo);
  const query = params.toString();
  return query ? `${base}?${query}` : base;
}

// --- Parsing ---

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

function tally(v: Json): Tally {
  return {
    spend: amount(v.spend),
    visits: num(v.visits),
    average: v.average ? amount(v.average) : null,
  };
}

export function parseDining(body: unknown): Dining {
  const b = obj(body);
  return {
    ...tally(b),
    dateFrom: str(b.date_from) ?? "",
    dateTo: str(b.date_to) ?? "",
    displayCurrency: str(b.display_currency) ?? "AED",
    tips: amount(b.tips),
    serviceCharges: amount(b.service_charges),
    months: list(b.months).map((m) => ({ ...tally(obj(m)), month: str(obj(m).month) ?? "" })),
  };
}

export function parseMerchants(body: unknown): Merchants {
  const b = obj(body);
  return {
    dateFrom: str(b.date_from) ?? "",
    dateTo: str(b.date_to) ?? "",
    displayCurrency: str(b.display_currency) ?? "AED",
    merchants: list(b.merchants).map((m) => {
      const row = obj(m);
      return {
        ...tally(row),
        id: str(row.id) ?? "",
        name: str(row.name) ?? "",
        country: str(row.country),
        platform: str(row.platform),
        lastVisit: str(row.last_visit),
      };
    }),
    platforms: list(b.platforms).map((p) => {
      const row = obj(p);
      return {
        ...tally(row),
        name: str(row.name) ?? "",
        countries: list(row.countries).map((c) => {
          const country = obj(c);
          return {
            ...tally(country),
            country: str(country.country),
            currency: str(country.currency),
            original: str(country.original),
          };
        }),
      };
    }),
  };
}

// --- Display ---

export function visitsLabel(count: number, noun: "visit" | "order" = "visit"): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

/** A platform country's spend as printed ("₹2,500"), when it's not already the shown currency. */
export function originalLabel(row: PlatformCountry, shownCurrency: string): string | null {
  if (row.original === null || row.currency === null || row.currency === shownCurrency) {
    return null;
  }
  return row.currency === "AED"
    ? formatMoney(row.original, "AED")
    : formatOriginal(row.original, row.currency);
}

/** Whether a platform is seen in more than one country: then it's a comparison. */
export function isComparison(platform: Platform): boolean {
  return platform.countries.length > 1;
}
