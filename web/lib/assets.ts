// The Assets and warranties tab (S-20.2): parsing the API's answers, status chips, filters and
// the warranty form.

import { formatTotal } from "@/lib/invoices";
import { paidWithLabel, parsePaidWith } from "@/lib/payments";
import type { SortColumn } from "@/lib/sort";
import type { ChipTone } from "@/lib/upload";

export type WarrantyStatus = "active" | "expiring" | "expired" | "none";
export type AssetStatus = "owned" | "sold" | "disposed";
export type WarrantyKind = "standard" | "extended";

export type AssetRow = {
  id: string;
  invoiceId: string;
  documentId: string;
  item: string;
  brand: string | null;
  model: string | null;
  product: string | null;
  category: string | null;
  merchant: string | null;
  date: string | null;
  currency: string | null;
  price: string | null; // in the invoice currency
  priceAed: string | null;
  status: AssetStatus;
  statusOn: string | null;
  warrantyStatus: WarrantyStatus;
  warrantyEndsOn: string | null;
  warrantySource: string | null;
  warrantyKind: WarrantyKind | null;
  serialNo: string | null;
  returnBy: string | null;
  /** "Travel card ••4821 on 3 Nov 2026" (S-28.3); null until a payment is linked. */
  paidWith: string | null;
};

export type AssetList = {
  items: AssetRow[];
  counts: Record<WarrantyStatus, number>;
  expiringDays: number;
};

export type Warranty = {
  kind: WarrantyKind;
  source: string;
  periodMonths: number;
  startsOn: string;
  endsOn: string;
  provider: string | null;
  serialNo: string | null;
  returnBy: string | null;
};

export type Photo = { id: string; filename: string; width: number; height: number };

export type AssetDetail = AssetRow & {
  invoiceNo: string | null;
  qty: string | null;
  documentFilename: string;
  warranties: Warranty[];
  photos: Photo[];
};

// --- Parsing: amounts stay decimal strings, never floats ---

type Json = Record<string, unknown>;

const obj = (v: unknown): Json => (v && typeof v === "object" ? (v as Json) : {});
const str = (v: unknown): string | null =>
  typeof v === "string" ? v : typeof v === "number" ? String(v) : null;
const num = (v: unknown): number => (typeof v === "number" ? v : 0);
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const oneOf = <T extends string>(v: unknown, values: readonly T[], fallback: T): T =>
  values.includes(v as T) ? (v as T) : fallback;

const WARRANTY_STATUSES = ["active", "expiring", "expired", "none"] as const;
const ASSET_STATUSES = ["owned", "sold", "disposed"] as const;
const KINDS = ["standard", "extended"] as const;

function parseRow(v: unknown): AssetRow {
  const r = obj(v);
  return {
    id: str(r.id) ?? "",
    invoiceId: str(r.invoice_id) ?? "",
    documentId: str(r.document_id) ?? "",
    item: str(r.item) ?? "",
    brand: str(r.brand),
    model: str(r.model),
    product: str(r.product),
    category: str(r.category),
    merchant: str(r.merchant),
    date: str(r.date),
    currency: str(r.currency),
    price: str(r.price),
    priceAed: str(r.price_aed),
    status: oneOf(r.status, ASSET_STATUSES, "owned"),
    statusOn: str(r.status_on),
    warrantyStatus: oneOf(r.warranty_status, WARRANTY_STATUSES, "none"),
    warrantyEndsOn: str(r.warranty_ends_on),
    warrantySource: str(r.warranty_source),
    warrantyKind: r.warranty_kind ? oneOf(r.warranty_kind, KINDS, "standard") : null,
    serialNo: str(r.serial_no),
    returnBy: str(r.return_by),
    paidWith: paidWithLabel(parsePaidWith(r.paid_with)),
  };
}

export function parseAssetList(body: unknown): AssetList {
  const b = obj(body);
  const counts = obj(b.counts);
  return {
    items: list(b.items).map(parseRow),
    counts: {
      active: num(counts.active),
      expiring: num(counts.expiring),
      expired: num(counts.expired),
      none: num(counts.none),
    },
    expiringDays: num(b.expiring_days) || 60,
  };
}

export function parseAssetDetail(body: unknown): AssetDetail {
  const b = obj(body);
  return {
    ...parseRow(b),
    invoiceNo: str(b.invoice_no),
    qty: str(b.qty),
    documentFilename: str(b.document_filename) ?? "invoice",
    warranties: list(b.warranties).map((v) => {
      const w = obj(v);
      return {
        kind: oneOf(w.kind, KINDS, "standard"),
        source: str(w.source) ?? "",
        periodMonths: num(w.period_months),
        startsOn: str(w.starts_on) ?? "",
        endsOn: str(w.ends_on) ?? "",
        provider: str(w.provider),
        serialNo: str(w.serial_no),
        returnBy: str(w.return_by),
      };
    }),
    photos: list(b.photos).map((v) => {
      const p = obj(v);
      return {
        id: str(p.id) ?? "",
        filename: str(p.filename) ?? "",
        width: num(p.width),
        height: num(p.height),
      };
    }),
  };
}

// --- Labels ---

const WARRANTY_CHIPS: Record<WarrantyStatus, { label: string; tone: ChipTone }> = {
  active: { label: "Active", tone: "ok" },
  expiring: { label: "Expiring soon", tone: "warn" },
  expired: { label: "Expired", tone: "error" },
  none: { label: "No warranty", tone: "neutral" },
};

/** The chip for an item: sold or disposed items say so instead of their warranty. */
export function assetChip(row: Pick<AssetRow, "status" | "warrantyStatus">): {
  label: string;
  tone: ChipTone;
} {
  if (row.status === "sold") return { label: "Sold", tone: "neutral" };
  if (row.status === "disposed") return { label: "Disposed", tone: "neutral" };
  return WARRANTY_CHIPS[row.warrantyStatus];
}

export function warrantyChip(status: WarrantyStatus): { label: string; tone: ChipTone } {
  return WARRANTY_CHIPS[status];
}

const SOURCES: Record<string, string> = {
  invoice: "From invoice",
  default: "Category default",
  user: "Set by you",
};

export function sourceLabel(source: string | null): string {
  return source ? (SOURCES[source] ?? source) : "-";
}

export function kindLabel(kind: WarrantyKind): string {
  return kind === "standard" ? "Warranty" : "Extended warranty";
}

/** "Apple MacBook Air" from brand and model, else the matched product's name when it says more
 * than the item's own name (not "Washing Machine" for "WASHING MACHINE 8KG"), else "". */
/** The item's price, AED first with the original next to it: "AED 2,019.50 · ₹45,502". With no
 * AED rate yet, the original amount alone rather than a blank (S-34.3). */
export function assetPrice(row: Pick<AssetRow, "price" | "currency" | "priceAed">): string {
  return formatTotal(row.price, row.currency, row.priceAed);
}

export function brandModel(row: Pick<AssetRow, "item" | "brand" | "model" | "product">): string {
  const named = [row.brand, row.model].filter(Boolean).join(" ");
  if (named) return named;
  const plain = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "");
  return row.product && !plain(row.item).includes(plain(row.product)) ? row.product : "";
}

/** "12 months", "2 years", "18 months". */
export function periodLabel(months: number): string {
  if (months > 0 && months % 12 === 0) {
    const years = months / 12;
    return `${years} year${years === 1 ? "" : "s"}`;
  }
  return `${months} month${months === 1 ? "" : "s"}`;
}

// --- Filters (kept in the URL) ---

export type AssetView = "owned" | "all";
export type AssetFilters = {
  view: AssetView;
  warranty: WarrantyStatus | "";
  /** Words matched in the item's name, brand, model and product (S-34.13). */
  q: string;
  category: string;
  /** The merchant the item was bought from. */
  shop: string;
  boughtFrom: string; // YYYY-MM-DD or ""
  boughtTo: string;
  /** In AED, as typed; "" for no limit. */
  priceMin: string;
  priceMax: string;
};

export const NO_ASSET_FILTERS: AssetFilters = {
  view: "owned",
  warranty: "",
  q: "",
  category: "",
  shop: "",
  boughtFrom: "",
  boughtTo: "",
  priceMin: "",
  priceMax: "",
};

const AMOUNT = /^\d+(\.\d{1,2})?$/;

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

// The URL key of each text filter.
const TEXT_KEYS: [keyof AssetFilters, string][] = [
  ["q", "q"],
  ["category", "category"],
  ["shop", "shop"],
  ["boughtFrom", "from"],
  ["boughtTo", "to"],
  ["priceMin", "min"],
  ["priceMax", "max"],
];

export function assetFiltersFromParams(params: URLSearchParams): AssetFilters {
  const value = (key: string) => (params.get(key) ?? "").trim();
  const date = (key: string) => (ISO_DATE.test(value(key)) ? value(key) : "");
  const amount = (key: string) => (AMOUNT.test(value(key)) ? value(key) : "");
  return {
    view: params.get("view") === "all" ? "all" : "owned",
    warranty: oneOf(params.get("warranty"), WARRANTY_STATUSES, "" as WarrantyStatus) || "",
    q: params.get("q") ?? "",
    category: value("category"),
    shop: value("shop"),
    boughtFrom: date("from"),
    boughtTo: date("to"),
    priceMin: amount("min"),
    priceMax: amount("max"),
  };
}

/** The page URL's query for `filters`, defaults left out. Other keys of `keep` (the sort) stay. */
export function assetFiltersToParams(
  filters: AssetFilters,
  keep: URLSearchParams = new URLSearchParams(),
): URLSearchParams {
  const params = new URLSearchParams();
  if (filters.view === "all") params.set("view", "all");
  if (filters.warranty) params.set("warranty", filters.warranty);
  for (const [key, urlKey] of TEXT_KEYS) {
    const value = filters[key].trim();
    if (value) params.set(urlKey, value);
  }
  for (const key of ["sort", "order"]) {
    const value = keep.get(key);
    if (value) params.set(key, value);
  }
  return params;
}

/** True when a filter beyond the warranty chips and the owned/all view narrows the list. */
export function hasAssetFilters(filters: AssetFilters): boolean {
  return TEXT_KEYS.some(([key]) => filters[key].trim() !== "");
}

// Case and accents are ignored when searching.
const folded = (text: string) =>
  text
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();

/** The item's price in AED as a number: its AED amount, or its own amount when it is in AED;
 * null when there is no AED rate yet. */
export function priceInAed(row: Pick<AssetRow, "price" | "currency" | "priceAed">): number | null {
  const aed = row.priceAed ?? (row.currency === "AED" ? row.price : null);
  if (aed === null) return null;
  const value = Number(aed);
  return Number.isFinite(value) ? value : null;
}

export function filterAssets(items: AssetRow[], filters: AssetFilters): AssetRow[] {
  const words = folded(filters.q).split(/\s+/).filter(Boolean);
  const min = filters.priceMin ? Number(filters.priceMin) : null;
  const max = filters.priceMax ? Number(filters.priceMax) : null;
  return items.filter((row) => {
    if (filters.view !== "all" && row.status !== "owned") return false;
    if (filters.warranty && !(row.status === "owned" && row.warrantyStatus === filters.warranty)) {
      return false;
    }
    if (words.length) {
      const haystack = folded([row.item, row.brand, row.model, row.product].join(" "));
      if (!words.every((word) => haystack.includes(word))) return false;
    }
    if (filters.category && row.category !== filters.category) return false;
    if (filters.shop && row.merchant !== filters.shop) return false;
    // A bound leaves out items without a date or an AED price: they can't be said to be inside it.
    if (filters.boughtFrom && !(row.date && row.date >= filters.boughtFrom)) return false;
    if (filters.boughtTo && !(row.date && row.date <= filters.boughtTo)) return false;
    if (min !== null || max !== null) {
      const price = priceInAed(row);
      if (price === null) return false;
      if (min !== null && price < min) return false;
      if (max !== null && price > max) return false;
    }
    return true;
  });
}

/** The categories and shops to pick from, A to Z, from the items themselves. */
export function assetFacets(items: AssetRow[]): { categories: string[]; shops: string[] } {
  const sorted = (values: (string | null)[]) =>
    [...new Set(values.filter((v): v is string => Boolean(v)))].sort((a, b) =>
      a.localeCompare(b, undefined, { sensitivity: "base" }),
    );
  return {
    categories: sorted(items.map((r) => r.category)),
    shops: sorted(items.map((r) => r.merchant)),
  };
}

// --- Sorting (S-34.13) ---

export const ASSET_SORT_KEYS = [
  "item",
  "merchant",
  "date",
  "price",
  "warranty",
  "expires",
  "source",
] as const;
export type AssetSortKey = (typeof ASSET_SORT_KEYS)[number];

// The warranty column sorts by its chip's words, as the table shows them.
export const ASSET_SORT: Record<AssetSortKey, SortColumn<AssetRow>> = {
  item: { kind: "text", value: (r) => r.item },
  merchant: { kind: "text", value: (r) => r.merchant },
  date: { kind: "date", value: (r) => r.date },
  price: { kind: "number", value: (r) => priceInAed(r) },
  warranty: { kind: "text", value: (r) => assetChip(r).label },
  expires: { kind: "date", value: (r) => r.warrantyEndsOn },
  source: { kind: "text", value: (r) => (r.warrantySource ? sourceLabel(r.warrantySource) : null) },
};

export function assetHref(id: string, listQuery = ""): string {
  const from = listQuery ? `?from=${encodeURIComponent(listQuery)}` : "";
  return `/assets/${encodeURIComponent(id)}${from}`;
}

/** The list to go back to: `from` is the list's own query string. */
export function assetsBackHref(from: string | null): string {
  if (!from || !/^[\w=&%.+-]*$/.test(from)) return "/assets";
  return `/assets?${from}`;
}

// --- The warranty form ---

export type WarrantyForm = {
  periodMonths: string;
  startsOn: string;
  provider: string;
  serialNo: string;
  returnBy: string;
};

export function warrantyForm(warranty: Warranty | undefined, fallbackStart: string): WarrantyForm {
  return {
    periodMonths: warranty ? String(warranty.periodMonths) : "12",
    startsOn: warranty?.startsOn ?? fallbackStart,
    provider: warranty?.provider ?? "",
    serialNo: warranty?.serialNo ?? "",
    returnBy: warranty?.returnBy ?? "",
  };
}

export const MAX_MONTHS = 600;

/** The problem with the form, for the user, or null when it can be saved. */
export function warrantyFormProblem(form: WarrantyForm): string | null {
  const months = Number(form.periodMonths);
  if (!/^\d+$/.test(form.periodMonths.trim()) || months < 1 || months > MAX_MONTHS) {
    return `The period must be 1 to ${MAX_MONTHS} months.`;
  }
  if (!ISO_DATE.test(form.startsOn)) return "Enter the start date.";
  if (form.returnBy && !ISO_DATE.test(form.returnBy)) return "Enter a valid return-by date.";
  if (form.provider.length > 200 || form.serialNo.length > 200) {
    return "Keep it under 200 characters.";
  }
  return null;
}

export function warrantyBody(form: WarrantyForm) {
  return {
    period_months: Number(form.periodMonths),
    starts_on: form.startsOn,
    provider: form.provider.trim() || null,
    serial_no: form.serialNo.trim() || null,
    return_by: form.returnBy || null,
  };
}

// --- Photos ---

export const PHOTO_TYPES = "image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif";

export function photoUrl(assetId: string, photoId: string): string {
  return `/api/assets/${encodeURIComponent(assetId)}/photos/${encodeURIComponent(photoId)}`;
}

export function invoiceFileUrl(documentId: string): string {
  return `/api/documents/${encodeURIComponent(documentId)}/file`;
}

const PHOTO_FALLBACK = "The photo couldn't be added. Try again.";

/** The message for a failed photo upload: the API's own reason when it gives one. */
export function photoErrorMessage(status: number, body: unknown): string {
  const detail = obj(body).detail;
  if ([404, 413, 422].includes(status) && typeof detail === "string" && detail) return detail;
  if (status === 413) return "The photo is too large.";
  return PHOTO_FALLBACK;
}
