// Insights (S-23.1): dining and platforms; tax paid (S-23.2); what changed against the period
// before, by category and over the week and month (S-34.17). The date range lives in the URL, and
// every sum is worked out by the API; amounts stay decimal strings, never floats.

import { formatMoney, formatOriginal } from "@/lib/invoices";
import { slotLabel } from "@/lib/behind";
import { categoryName, shownAmount, type Amount } from "@/lib/overview";

export const DINING_PATH = "/insights/dining";
export const MERCHANTS_PATH = "/insights/merchants";
export const TAX_PATH = "/insights/tax";
export const TAX_CSV_PATH = "/insights/tax.csv";
export const CHANGES_PATH = "/insights/changes";
/** The full tax tables and their CSV (S-34.17); Insights shows a summary. */
export const TAX_PAGE = "/insights/tax";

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
  id: string | null; // null: a merchant only statement rows name (S-29.1)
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

/** Tax as printed, in the group's currency, and in AED at each invoice's own rate. */
export type TaxAmount = { original: string; aed: string };

/** Tax by kind (only the kinds seen), their total, and how many invoices it came from. */
export type TaxTotals = {
  byKind: Record<string, TaxAmount>;
  total: TaxAmount;
  invoices: number;
};

/** One country's tax in one currency, month by month (oldest first, months with tax only). */
export type TaxGroup = TaxTotals & {
  country: string | null;
  currency: string | null;
  kinds: string[];
  months: (TaxTotals & { month: string })[];
};

export type TaxPaid = {
  dateFrom: string;
  dateTo: string;
  totalAed: string;
  groups: TaxGroup[];
};

/** Headline figures for a period. */
export type Headline = {
  spend: Amount;
  purchases: number;
  average: Amount | null; // spend per purchase; null with none
  dining: Amount;
  diningShare: string | null; // dining's percent of spend
};

/** Now against before: percents (null with nothing before); dining's share in points. */
export type HeadlineChange = {
  spend: string | null;
  purchases: string | null;
  average: string | null;
  diningShare: string | null;
};

/** What is behind an amount (S-34.9): how many invoices and bank and card rows. */
type Behind = { invoices: number; bankRows: number };

export type CategoryChange = Behind & {
  id: string | null; // null: uncategorised, or unaccounted cash
  name: string | null;
  cashUnaccounted: boolean;
  now: Amount;
  before: Amount;
  change: Amount;
  percent: string | null; // null: nothing before
};

/** A heatmap cell: ISO weekday (Monday is 1) and part of the month (1-4). */
export type HeatCell = Behind & {
  weekday: number;
  part: number;
  spend: Amount;
  purchases: number;
};

export type Changes = {
  dateFrom: string;
  dateTo: string;
  beforeFrom: string;
  beforeTo: string;
  displayCurrency: string;
  now: Headline;
  before: Headline;
  change: HeadlineChange;
  categories: CategoryChange[]; // most change first
  cells: HeatCell[];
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

function taxAmount(v: unknown): TaxAmount {
  const a = obj(v);
  return { original: str(a.original) ?? "0.00", aed: str(a.aed) ?? "0.00" };
}

function taxTotals(v: Json): TaxTotals {
  const byKind = Object.fromEntries(
    Object.entries(obj(v.by_kind)).map(([kind, amount]) => [kind, taxAmount(amount)]),
  );
  return { byKind, total: taxAmount(v.total), invoices: num(v.invoices) };
}

export function parseTax(body: unknown): TaxPaid {
  const b = obj(body);
  return {
    dateFrom: str(b.date_from) ?? "",
    dateTo: str(b.date_to) ?? "",
    totalAed: str(b.total_aed) ?? "0.00",
    groups: list(b.groups).map((g) => {
      const row = obj(g);
      return {
        ...taxTotals(row),
        country: str(row.country),
        currency: str(row.currency),
        kinds: list(row.kinds).flatMap((k) => (typeof k === "string" ? [k] : [])),
        months: list(row.months).map((m) => ({
          ...taxTotals(obj(m)),
          month: str(obj(m).month) ?? "",
        })),
      };
    }),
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
        id: str(row.id),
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

function headline(v: unknown): Headline {
  const h = obj(v);
  return {
    spend: amount(h.spend),
    purchases: num(h.purchases),
    average: h.average ? amount(h.average) : null,
    dining: amount(h.dining),
    diningShare: str(h.dining_share),
  };
}

const behindCounts = (v: Json): Behind => ({
  invoices: num(v.invoices),
  bankRows: num(v.bank_rows),
});

export function parseChanges(body: unknown): Changes {
  const b = obj(body);
  const change = obj(b.change);
  return {
    dateFrom: str(b.date_from) ?? "",
    dateTo: str(b.date_to) ?? "",
    beforeFrom: str(b.before_from) ?? "",
    beforeTo: str(b.before_to) ?? "",
    displayCurrency: str(b.display_currency) ?? "AED",
    now: headline(b.now),
    before: headline(b.before),
    change: {
      spend: str(change.spend),
      purchases: str(change.purchases),
      average: str(change.average),
      diningShare: str(change.dining_share),
    },
    categories: list(b.categories).map((c) => {
      const row = obj(c);
      return {
        ...behindCounts(row),
        id: str(row.id),
        name: str(row.name),
        cashUnaccounted: row.cash_unaccounted === true,
        now: amount(row.now),
        before: amount(row.before),
        change: amount(row.change),
        percent: str(row.percent),
      };
    }),
    cells: list(b.cells).map((c) => {
      const row = obj(c);
      return {
        ...behindCounts(row),
        weekday: num(row.weekday),
        part: num(row.part),
        spend: amount(row.spend),
        purchases: num(row.purchases),
      };
    }),
  };
}

// --- Display ---

/** Spending now but none in the period before (S-35.6): nothing to compare against, so the page
 * says so once instead of "New" on every figure, and shows no change by category. */
export function noEarlierData(changes: Pick<Changes, "now" | "before">): boolean {
  const { now, before } = changes;
  const spentBefore = before.purchases > 0 || Number(before.spend.aed) !== 0;
  const spentNow = now.purchases > 0 || Number(now.spend.aed) !== 0;
  return spentNow && !spentBefore;
}

/** "+12.5%", "-8%", "No change"; from double up, how many times: "4.8×", "17×"; "New" with
 * nothing before (a null percent). */
export function changeLabel(percent: string | null): string {
  if (percent === null) return "New";
  const value = Number(percent);
  if (!Number.isFinite(value) || value === 0) return "No change";
  if (value >= 100) {
    const times = 1 + value / 100;
    const shown =
      times < 10 ? String(Math.round(times * 10) / 10) : Math.round(times).toLocaleString("en");
    return `${shown}×`;
  }
  return `${value > 0 ? "+" : "-"}${Math.abs(value)}%`;
}

/** Dining's share, now against before, in percentage points: "+2.5 pts", "-19.3 pts". */
export function pointsLabel(points: string | null): string | null {
  if (points === null) return null;
  const value = Number(points);
  if (!Number.isFinite(value)) return null;
  if (value === 0) return "No change";
  return `${value > 0 ? "+" : "-"}${Math.abs(value)} pts`;
}

/** A change with its sign in front: "+AED 70.00", "-₹1,590.91", "AED 0.00". */
export function signedAmount(change: Amount, currency: string): string {
  const shown = shownAmount(change, currency);
  const negative = shown.includes("-");
  const plain = shown.replace("-", "");
  if (negative) return `-${plain}`;
  return Number(change.aed) > 0 ? `+${plain}` : plain;
}

/** Up, down or flat, from a signed decimal string; null (nothing before) reads as up. */
export function direction(value: string | null): "up" | "down" | "flat" {
  if (value === null) return "up";
  const n = Number(value);
  return n > 0 ? "up" : n < 0 ? "down" : "flat";
}

/** How dark a heatmap cell is: 0 (nothing) to 4 (the most spent), against the biggest cell. */
export function heatLevel(value: string, max: string): 0 | 1 | 2 | 3 | 4 {
  const v = Number(value);
  const m = Number(max);
  if (!(v > 0) || !(m > 0)) return 0;
  return Math.min(4, Math.max(1, Math.ceil((v / m) * 4))) as 1 | 2 | 3 | 4;
}

/** The biggest change up and down, for a one-line takeaway; null when nothing moved. */
export function biggestMoves(categories: CategoryChange[]): {
  up: CategoryChange | null;
  down: CategoryChange | null;
} {
  let up: CategoryChange | null = null;
  let down: CategoryChange | null = null;
  for (const c of categories) {
    const n = Number(c.change.aed);
    if (n > 0 && (!up || n > Number(up.change.aed))) up = c;
    if (n < 0 && (!down || n < Number(down.change.aed))) down = c;
  }
  return { up, down };
}

export function purchasesLabel(count: number): string {
  return `${count} ${count === 1 ? "purchase" : "purchases"}`;
}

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

const TAX_LABELS: Record<string, string> = {
  cgst: "CGST",
  sgst: "SGST",
  igst: "IGST",
  cess: "Cess",
  gst: "GST, not split",
  vat: "VAT",
  tax: "Tax",
};

/** A kind of tax as a column heading. */
export function taxKindLabel(kind: string): string {
  return TAX_LABELS[kind] ?? kind.toUpperCase();
}

/** The tax as printed ("₹1,180"), when the group's currency isn't AED: shown next to the AED. */
export function taxOriginalLabel(amount: TaxAmount, currency: string | null): string | null {
  if (currency === null || currency === "AED") return null;
  return formatOriginal(amount.original, currency);
}

/** Where the browser downloads the CSV of the range's tax (same-origin API pass-through). */
export function taxCsvHref(range: InsightsRange): string {
  return `/api${insightsPath(TAX_CSV_PATH, range)}`;
}

/** "Groceries grew most, +AED 70.00 · Dining fell most, -AED 20.00"; null when nothing moved. */
export function changeTakeaway(categories: CategoryChange[], currency: string): string | null {
  const { up, down } = biggestMoves(categories);
  const parts = [];
  if (up) {
    const name = categoryName(up.name, up.cashUnaccounted);
    parts.push(`${name} grew most, ${signedAmount(up.change, currency)}`);
  }
  if (down) {
    const name = categoryName(down.name, down.cashUnaccounted);
    parts.push(`${name} fell most, ${signedAmount(down.change, currency)}`);
  }
  return parts.length ? parts.join(" · ") : null;
}

/** "Most spent on Fridays, days 1–7: AED 100.00"; null with nothing spent. */
export function heatTakeaway(cells: HeatCell[], currency: string): string | null {
  let top: HeatCell | null = null;
  for (const cell of cells) {
    if (Number(cell.spend.aed) > 0 && (!top || Number(cell.spend.aed) > Number(top.spend.aed))) {
      top = cell;
    }
  }
  if (!top) return null;
  return `Most spent on ${slotLabel(top.weekday, top.part)}: ${shownAmount(top.spend, currency)}`;
}
