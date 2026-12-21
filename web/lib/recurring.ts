// The Recurring tab (S-21.1): parsing the API's answer and the labels it needs.

import type { Amount } from "@/lib/overview";

export const RECURRING_PATH = "/recurring";

export type RecurringMonth = { month: string; amount: Amount; partial: boolean };

export type RecurringProduct = {
  id: string;
  name: string;
  unit: string | null;
  purchases: number;
  avgGapDays: number;
  lastBoughtOn: string;
  monthly: Amount | null; // null: first bought this month
};

export type Recurring = {
  displayCurrency: string;
  months: RecurringMonth[];
  estimate: { month: string; amount: Amount; basedOn: string[] } | null;
  products: RecurringProduct[];
};

// --- Parsing: amounts stay decimal strings, never floats ---

type Json = Record<string, unknown>;

const obj = (v: unknown): Json => (v && typeof v === "object" ? (v as Json) : {});
const str = (v: unknown): string | null =>
  typeof v === "string" ? v : typeof v === "number" ? String(v) : null;
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);

function amount(v: unknown): Amount {
  const a = obj(v);
  return { aed: str(a.aed) ?? "0.00", display: str(a.display) };
}

export function parseRecurring(body: unknown): Recurring {
  const b = obj(body);
  const estimate = b.estimate ? obj(b.estimate) : null;
  return {
    displayCurrency: str(b.display_currency) ?? "AED",
    months: list(b.months).map((m) => {
      const month = obj(m);
      return {
        month: str(month.month) ?? "",
        amount: amount(month.amount),
        partial: month.partial === true,
      };
    }),
    estimate: estimate
      ? {
          month: str(estimate.month) ?? "",
          amount: amount(estimate.amount),
          basedOn: list(estimate.based_on).map((d) => str(d) ?? ""),
        }
      : null,
    products: list(b.products).map((p) => {
      const product = obj(p);
      return {
        id: str(product.id) ?? "",
        name: str(product.name) ?? "",
        unit: str(product.unit),
        purchases: typeof product.purchases === "number" ? product.purchases : 0,
        avgGapDays: Number(str(product.avg_gap_days) ?? 0),
        lastBoughtOn: str(product.last_bought_on) ?? "",
        monthly: product.monthly ? amount(product.monthly) : null,
      };
    }),
  };
}

// --- Labels ---

/** How often a product is bought, from its average gap: "Every 3 days", "Weekly", "Monthly". */
export function frequencyLabel(avgGapDays: number): string {
  if (!(avgGapDays > 0)) return "";
  if (avgGapDays < 1.5) return "Daily";
  if (avgGapDays < 10) return `Every ${Math.round(avgGapDays)} days`;
  if (avgGapDays < 25) {
    const weeks = Math.round(avgGapDays / 7);
    return weeks === 1 ? "Weekly" : `Every ${weeks} weeks`;
  }
  if (avgGapDays < 45) return "Monthly";
  return `Every ${Math.round(avgGapDays / 30)} months`;
}

/** "Bought 31 times", from the number of days it was bought. */
export function purchasesLabel(purchases: number): string {
  return `Bought ${purchases} time${purchases === 1 ? "" : "s"}`;
}

/** What an estimate averages: "Average of the last 3 full months", or "Last full month". */
export function estimateNote(basedOn: string[]): string {
  if (basedOn.length === 0) return "";
  if (basedOn.length === 1) return "Last full month";
  return `Average of the last ${basedOn.length} full months`;
}

/** "2027-01-01" → "January 2027", the month an estimate is for. */
export function longMonth(month: string): string {
  const [year, m] = month.split("-").map(Number);
  if (!year || !m) return month;
  return new Date(Date.UTC(year, m - 1, 1)).toLocaleDateString("en-GB", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
}

/** True when there's nothing to chart: no consumables spend in any month. */
export function hasNoSpend(months: RecurringMonth[]): boolean {
  return months.every((m) => Number(m.amount.aed) === 0);
}

// --- A product's prices (S-21.2) ---

export type PricePoint = {
  date: string;
  invoiceId: string;
  merchant: string | null;
  quantity: string; // in the product's unit
  paid: Amount;
  unitPrice: Amount;
};

export type StorePrice = {
  merchantId: string | null;
  merchant: string | null;
  unitPrice: Amount;
  purchases: number;
  vsCheapestPct: number; // 0 for the cheapest
};

export type ProductPrices = {
  id: string;
  name: string;
  unit: string; // L, kg or pcs
  displayCurrency: string;
  points: PricePoint[]; // by date
  stores: StorePrice[]; // cheapest first
  storesSince: string;
};

export function productPricesPath(id: string): string {
  return `/recurring/products/${encodeURIComponent(id)}/prices`;
}

/** The page for one product's prices. */
export function productHref(id: string): string {
  return `/recurring/products/${encodeURIComponent(id)}`;
}

export function parseProductPrices(body: unknown): ProductPrices {
  const b = obj(body);
  return {
    id: str(b.id) ?? "",
    name: str(b.name) ?? "",
    unit: str(b.unit) ?? "pcs",
    displayCurrency: str(b.display_currency) ?? "AED",
    points: list(b.points).map((p) => {
      const point = obj(p);
      return {
        date: str(point.date) ?? "",
        invoiceId: str(point.invoice_id) ?? "",
        merchant: str(point.merchant),
        quantity: str(point.quantity) ?? "0",
        paid: amount(point.paid),
        unitPrice: amount(point.unit_price),
      };
    }),
    stores: list(b.stores).map((s) => {
      const row = obj(s);
      return {
        merchantId: str(row.merchant_id),
        merchant: str(row.merchant),
        unitPrice: amount(row.unit_price),
        purchases: typeof row.purchases === "number" ? row.purchases : 0,
        vsCheapestPct: Number(str(row.vs_cheapest_pct) ?? 0),
      };
    }),
    storesSince: str(b.stores_since) ?? "",
  };
}

const UNIT_WORDS: Record<string, string> = { L: "litre", kg: "kg", pcs: "piece" };

/** "litre", "kg" or "piece": what a unit price is per. */
export function unitWord(unit: string): string {
  return UNIT_WORDS[unit] ?? unit;
}

/** "AED 5.60 / L", "INR 16.50 / piece": a price for one unit. */
export function perUnit(price: string, unit: string): string {
  return `${price} / ${unit === "pcs" ? "piece" : unit}`;
}

/** "Unknown store" when an invoice has no merchant. */
export function storeLabel(merchant: string | null): string {
  return merchant ?? "Unknown store";
}

/** How a store compares with the cheapest: "Cheapest", "7.1% more". */
export function vsCheapestLabel(pct: number): string {
  if (!(pct > 0)) return "Cheapest";
  return `${pct.toFixed(1).replace(/\.0$/, "")}% more`;
}

/** "2 L", "1.25 kg", "30 pieces": a quantity bought. */
export function quantityLabel(quantity: string, unit: string): string {
  const n = Number(quantity);
  const shown = Number.isFinite(n) ? String(Number(n.toFixed(3))) : quantity;
  if (unit === "pcs") return `${shown} piece${n === 1 ? "" : "s"}`;
  return `${shown} ${unit}`;
}

/** The latest, lowest and highest prices paid (by the AED price; the earliest wins a tie). */
export function priceExtremes(
  points: PricePoint[],
): { latest: PricePoint; lowest: PricePoint; highest: PricePoint } | null {
  if (points.length === 0) return null;
  let lowest = points[0];
  let highest = points[0];
  for (const p of points) {
    if (Number(p.unitPrice.aed) < Number(lowest.unitPrice.aed)) lowest = p;
    if (Number(p.unitPrice.aed) > Number(highest.unitPrice.aed)) highest = p;
  }
  return { latest: points[points.length - 1], lowest, highest };
}
