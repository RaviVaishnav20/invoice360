// Trips in Insights (S-22.3): parsing the API's answers and the labels they need.

import { formatTotal } from "@/lib/invoices";
import type { Amount } from "@/lib/overview";

export const TRIPS_PATH = "/trips";

export type TripRole = "flight" | "hotel" | "local";

export type Trip = {
  id: string;
  name: string | null; // the user's own name; null: the destination and dates
  destination: string | null;
  destinationCountry: string | null;
  startDate: string;
  endDate: string;
  total: Amount;
  flights: Amount;
  hotel: Amount;
  local: Amount;
  items: number;
  notConverted: number; // items without an AED amount yet, not in the total
};

export type TripItem = {
  id: string; // the invoice, or the statement row: what split and take out name
  invoiceId: string | null; // null: statement-only spend (S-29.1), with no page to open
  role: TripRole;
  date: string;
  merchant: string | null;
  docKind: string | null;
  currency: string | null;
  amount: string | null; // as printed
  amountAed: Amount | null;
  removed: boolean; // taken out by the user: not counted
};

export type Trips = { displayCurrency: string; trips: Trip[] };
export type TripDetail = { displayCurrency: string; trip: Trip; items: TripItem[] };
export type TripRef = {
  id: string;
  name: string | null;
  destination: string | null;
  startDate: string;
  endDate: string;
};
export type InvoiceTrip = { trip: TripRef | null; removed: boolean };

export const tripPath = (id: string) => `${TRIPS_PATH}/${encodeURIComponent(id)}`;
export const tripHref = (id: string) => `/insights/trips/${encodeURIComponent(id)}`;
export const invoiceTripPath = (invoiceId: string) =>
  `${TRIPS_PATH}/for-invoice/${encodeURIComponent(invoiceId)}`;

// --- Parsing: amounts stay decimal strings, never floats ---

type Json = Record<string, unknown>;

const obj = (v: unknown): Json => (v && typeof v === "object" ? (v as Json) : {});
const str = (v: unknown): string | null =>
  typeof v === "string" ? v : typeof v === "number" ? String(v) : null;
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const count = (v: unknown): number => (typeof v === "number" ? v : 0);

function amount(v: unknown): Amount {
  const a = obj(v);
  return { aed: str(a.aed) ?? "0.00", display: str(a.display) };
}

const ROLES: readonly string[] = ["flight", "hotel", "local"];

function parseRef(v: unknown): TripRef {
  const t = obj(v);
  return {
    id: str(t.id) ?? "",
    name: str(t.name),
    destination: str(t.destination),
    startDate: str(t.start_date) ?? "",
    endDate: str(t.end_date) ?? "",
  };
}

export function parseTrip(v: unknown): Trip {
  const t = obj(v);
  return {
    ...parseRef(t),
    destinationCountry: str(t.destination_country),
    total: amount(t.total),
    flights: amount(t.flights),
    hotel: amount(t.hotel),
    local: amount(t.local),
    items: count(t.items),
    notConverted: count(t.not_converted),
  };
}

function parseItem(v: unknown): TripItem {
  const i = obj(v);
  const role = str(i.role);
  return {
    id: str(i.id) ?? str(i.invoice_id) ?? "",
    invoiceId: str(i.invoice_id),
    role: role && ROLES.includes(role) ? (role as TripRole) : "local",
    date: str(i.date) ?? "",
    merchant: str(i.merchant),
    docKind: str(i.doc_kind),
    currency: str(i.currency),
    amount: str(i.amount),
    amountAed: i.amount_aed ? amount(i.amount_aed) : null,
    removed: i.removed === true,
  };
}

export function parseTrips(body: unknown): Trips {
  const b = obj(body);
  return { displayCurrency: str(b.display_currency) ?? "AED", trips: list(b.trips).map(parseTrip) };
}

export function parseTripDetail(body: unknown): TripDetail {
  const b = obj(body);
  return {
    displayCurrency: str(b.display_currency) ?? "AED",
    trip: parseTrip(b.trip),
    items: list(b.items).map(parseItem),
  };
}

export function parseInvoiceTrip(body: unknown): InvoiceTrip {
  const b = obj(body);
  return { trip: b.trip ? parseRef(b.trip) : null, removed: b.removed === true };
}

// --- Labels ---

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function parts(date: string): [number, number, number] | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
}

/**
 * A trip's dates: "14–17 Jan", "30 Jan – 2 Feb", "15 Jan" for one day, and the year after the last
 * day when it isn't `currentYear` ("28 Dec 2025 – 3 Jan 2026" across years).
 */
export function dateRange(start: string, end: string, currentYear: number): string {
  const a = parts(start);
  const b = parts(end);
  if (!a || !b) return "";
  const [ya, ma, da] = a;
  const [yb, mb, db] = b;
  const year = (y: number) => (y === currentYear ? "" : ` ${y}`);
  if (ya !== yb) {
    return `${da} ${MONTHS[ma - 1]} ${ya} – ${db} ${MONTHS[mb - 1]} ${yb}`;
  }
  if (ma !== mb) return `${da} ${MONTHS[ma - 1]} – ${db} ${MONTHS[mb - 1]}${year(yb)}`;
  if (da !== db) return `${da}–${db} ${MONTHS[mb - 1]}${year(yb)}`;
  return `${da} ${MONTHS[mb - 1]}${year(yb)}`;
}

/** The trip's title: the user's own name, else "Mumbai, 14–17 Jan". */
export function tripTitle(trip: TripRef, currentYear: number): string {
  if (trip.name) return trip.name;
  const dates = dateRange(trip.startDate, trip.endDate, currentYear);
  return trip.destination ? `${trip.destination}, ${dates}` : `Trip, ${dates}`;
}

/** "4 days", from the first to the last day, both included. */
export function daysLabel(start: string, end: string): string {
  const a = parts(start);
  const b = parts(end);
  if (!a || !b) return "";
  const days =
    Math.round((Date.UTC(b[0], b[1] - 1, b[2]) - Date.UTC(a[0], a[1] - 1, a[2])) / 86_400_000) + 1;
  return `${days} day${days === 1 ? "" : "s"}`;
}

export const ROLE_LABELS: Record<TripRole, string> = {
  flight: "Flights",
  hotel: "Hotel",
  local: "Local",
};

/** Each part's share of the total, in whole percent, for the split bar. Parts with nothing (or a
 * negative amount, after a refund) get 0; an empty trip gets 0 everywhere. */
export function splitShares(trip: Trip): Record<TripRole, number> {
  const values: Record<TripRole, number> = {
    flight: Math.max(Number(trip.flights.aed), 0),
    hotel: Math.max(Number(trip.hotel.aed), 0),
    local: Math.max(Number(trip.local.aed), 0),
  };
  const sum = values.flight + values.hotel + values.local;
  if (!(sum > 0)) return { flight: 0, hotel: 0, local: 0 };
  return {
    flight: Math.round((values.flight / sum) * 100),
    hotel: Math.round((values.hotel / sum) * 100),
    local: Math.round((values.local / sum) * 100),
  };
}

/** An item's amount: the display currency first (AED by default), with the printed one next to it. */
export function itemAmount(item: TripItem, displayCurrency: string): string {
  return formatTotal(item.amount, item.currency, item.amountAed?.aed ?? null, {
    currency: displayCurrency,
    amount: item.amountAed?.display ?? null,
  });
}

/** "3 items", and how many aren't in the total yet for want of an exchange rate. */
export function itemsLabel(trip: Trip): string {
  const items = `${trip.items} item${trip.items === 1 ? "" : "s"}`;
  return trip.notConverted > 0 ? `${items} · ${trip.notConverted} not converted yet` : items;
}
