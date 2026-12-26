// Travel (S-34.20): every flight the user has taken. The API's answer, read safely, and how each
// flight is shown: its route by city with the airport code, its airline and flight number, its
// travellers and its price (AED first, the original currency next to it).

import { formatTotal } from "@/lib/invoices";

export const FLIGHTS_PATH = "/flights";
export const TRAVEL_HREF = "/travel";

export type Place = { code: string | null; label: string | null; country: string | null };

export type FlightDocument = {
  id: string;
  filename: string | null;
  docKind: string | null;
  invoiceId: string | null;
};

export type Flight = {
  id: string;
  date: string;
  time: string | null;
  origin: string | null;
  destination: string | null;
  from: Place;
  to: Place;
  airline: string | null;
  flightNumber: string | null;
  bookingReference: string | null;
  cabin: string | null;
  passengers: string[];
  people: string[];
  amount: string | null;
  currency: string | null;
  amountAed: string | null;
  distanceKm: number | null;
  source: "auto" | "user";
  documents: FlightDocument[];
};

export type TravelTotals = {
  flights: number;
  countries: number;
  airlines: number;
  distanceKm: number;
};

export type Travel = {
  flights: Flight[];
  totals: TravelTotals;
  years: { year: number; flights: number }[];
  options: { years: number[]; people: string[]; airlines: string[]; countries: string[] };
};

export type TravelFilters = {
  year: string;
  person: string;
  airline: string;
  country: string;
};

export const NO_FILTERS: TravelFilters = { year: "", person: "", airline: "", country: "" };

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
const DECIMAL = /^-?\d+(\.\d+)?$/;

type Raw = Record<string, unknown>;
const obj = (v: unknown): Raw => (v && typeof v === "object" ? (v as Raw) : {});
const text = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v : null);
const count = (v: unknown): number =>
  typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.round(v) : 0;
const decimal = (v: unknown): string | null =>
  typeof v === "string" && DECIMAL.test(v) ? v : typeof v === "number" ? String(v) : null;
const strings = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((s): s is string => typeof s === "string" && s.trim() !== "") : [];

function parsePlace(raw: unknown): Place {
  const r = obj(raw);
  return { code: text(r.code), label: text(r.label), country: text(r.country) };
}

function parseDocument(raw: unknown): FlightDocument | null {
  const r = obj(raw);
  const id = text(r.id);
  if (!id) return null;
  return {
    id,
    filename: text(r.filename),
    docKind: text(r.doc_kind),
    invoiceId: text(r.invoice_id),
  };
}

/** One flight from the API, or null when it isn't one. */
export function parseFlight(raw: unknown): Flight | null {
  const r = obj(raw);
  const id = text(r.id);
  const date =
    typeof r.flight_date === "string" && ISO_DATE.test(r.flight_date) ? r.flight_date : null;
  if (!id || !date) return null;
  const distance = typeof r.distance_km === "number" && r.distance_km >= 0 ? r.distance_km : null;
  return {
    id,
    date,
    time: text(r.departure_time),
    origin: text(r.origin),
    destination: text(r.destination),
    from: parsePlace(r.origin_place),
    to: parsePlace(r.destination_place),
    airline: text(r.airline),
    flightNumber: text(r.flight_number),
    bookingReference: text(r.booking_reference),
    cabin: text(r.cabin),
    passengers: strings(r.passengers),
    people: strings(r.people),
    amount: decimal(r.amount),
    currency: text(r.currency),
    amountAed: decimal(r.amount_aed),
    distanceKm: distance,
    source: r.source === "user" ? "user" : "auto",
    documents: Array.isArray(r.documents)
      ? r.documents.map(parseDocument).filter((d): d is FlightDocument => d !== null)
      : [],
  };
}

export function parseTravel(raw: unknown): Travel {
  const r = obj(raw);
  const totals = obj(r.totals);
  const options = obj(r.options);
  return {
    flights: Array.isArray(r.flights)
      ? r.flights.map(parseFlight).filter((f): f is Flight => f !== null)
      : [],
    totals: {
      flights: count(totals.flights),
      countries: count(totals.countries),
      airlines: count(totals.airlines),
      distanceKm: count(totals.distance_km),
    },
    years: Array.isArray(r.years)
      ? r.years.flatMap((y) => {
          const year = obj(y).year;
          return typeof year === "number" ? [{ year, flights: count(obj(y).flights) }] : [];
        })
      : [],
    options: {
      years: Array.isArray(options.years)
        ? options.years.filter((y): y is number => typeof y === "number")
        : [],
      people: strings(options.people),
      airlines: strings(options.airlines),
      countries: strings(options.countries),
    },
  };
}

/** The API path for these filters; empty ones are left out. */
export function travelPath(filters: TravelFilters): string {
  const query = new URLSearchParams();
  for (const key of ["year", "person", "airline", "country"] as const) {
    if (filters[key]) query.set(key, filters[key]);
  }
  const qs = query.toString();
  return qs ? `${FLIGHTS_PATH}?${qs}` : FLIGHTS_PATH;
}

/** The flights by year, newest year first, keeping each year's order. */
export function byYear(flights: readonly Flight[]): { year: number; flights: Flight[] }[] {
  const groups = new Map<number, Flight[]>();
  for (const flight of flights) {
    const year = Number(flight.date.slice(0, 4));
    groups.set(year, [...(groups.get(year) ?? []), flight]);
  }
  return [...groups.entries()]
    .sort(([a], [b]) => b - a)
    .map(([year, rows]) => ({ year, flights: rows }));
}

/** "Dubai" for a place, else the place as printed, else a dash. */
export function placeName(place: Place, printed: string | null): string {
  return place.label ?? printed ?? "—";
}

/** "Dubai DXB → Mumbai BOM". The code shows only when it isn't the name already. */
export function routeLabel(flight: Pick<Flight, "from" | "to" | "origin" | "destination">): string {
  const one = (place: Place, printed: string | null) => {
    const name = placeName(place, printed);
    return place.code && place.code !== name ? `${name} ${place.code}` : name;
  };
  return `${one(flight.from, flight.origin)} → ${one(flight.to, flight.destination)}`;
}

/** "EK501" → "EK 501", for reading. */
export function formatFlightNumber(value: string | null): string | null {
  if (!value) return null;
  const match = /^([0-9A-Z]{2})(\d{1,4}[A-Z]?)$/.exec(value);
  return match ? `${match[1]} ${match[2]}` : value;
}

/** "Emirates · EK 501", or whichever of the two is known. */
export function airlineLine(flight: Pick<Flight, "airline" | "flightNumber">): string {
  return (
    [flight.airline, formatFlightNumber(flight.flightNumber)].filter(Boolean).join(" · ") || "—"
  );
}

/** The price, AED first; "Not known" when no document gave one. */
export function priceLabel(flight: Pick<Flight, "amount" | "currency" | "amountAed">): string {
  if (flight.amount === null || !flight.currency) return "Not known";
  return formatTotal(flight.amount, flight.currency, flight.amountAed);
}

/** "12,345 km". */
export function formatDistance(km: number): string {
  return `${km.toLocaleString("en-GB")} km`;
}

/** "1 flight", "3 flights". */
export function flightsLabel(count: number): string {
  return `${count} ${count === 1 ? "flight" : "flights"}`;
}

/** Where a flight's document opens: its invoice, or the document itself (a boarding pass). */
export function documentHref(doc: FlightDocument): string {
  return doc.invoiceId
    ? `/invoices/${encodeURIComponent(doc.invoiceId)}`
    : `/upload?doc=${encodeURIComponent(doc.id)}`;
}

/** What a document is, in a word or two. */
export function documentKindLabel(docKind: string | null): string {
  if (docKind === "travel_record") return "Travel record";
  if (docKind === "flight_ticket") return "E-ticket";
  return "Invoice";
}

// --- The add or edit form ---

export type FlightForm = {
  date: string;
  time: string;
  origin: string;
  destination: string;
  airline: string;
  flightNumber: string;
  bookingReference: string;
  cabin: string;
  passengers: string;
  amount: string;
  currency: string;
};

export const EMPTY_FORM: FlightForm = {
  date: "",
  time: "",
  origin: "",
  destination: "",
  airline: "",
  flightNumber: "",
  bookingReference: "",
  cabin: "",
  passengers: "",
  amount: "",
  currency: "",
};

export function flightForm(flight: Flight): FlightForm {
  return {
    date: flight.date,
    time: flight.time ?? "",
    origin: flight.origin ?? "",
    destination: flight.destination ?? "",
    airline: flight.airline ?? "",
    flightNumber: formatFlightNumber(flight.flightNumber) ?? "",
    bookingReference: flight.bookingReference ?? "",
    cabin: flight.cabin ?? "",
    passengers: flight.passengers.join("\n"),
    amount: flight.amount ?? "",
    currency: flight.currency ?? "",
  };
}

export type FlightBody = {
  flight_date: string;
  departure_time: string | null;
  origin: string | null;
  destination: string | null;
  airline: string | null;
  flight_number: string | null;
  booking_reference: string | null;
  cabin: string | null;
  passengers: string[];
  amount: string | null;
  currency: string | null;
};

const orNull = (value: string): string | null => value.trim() || null;

/** The API body for a form, or the message to show when it can't be sent. */
export function flightBody(form: FlightForm): FlightBody | string {
  if (!ISO_DATE.test(form.date)) return "Enter the date of the flight.";
  if (form.time && !/^([01]\d|2[0-3]):[0-5]\d$/.test(form.time)) return "Enter the time as HH:MM.";
  const flightNumber = orNull(form.flightNumber.toUpperCase());
  const origin = orNull(form.origin);
  const destination = orNull(form.destination);
  if (!flightNumber && (!origin || !destination)) {
    return "Enter the flight number, or where it flew from and to.";
  }
  const amount = orNull(form.amount.replace(/,/g, ""));
  const currency = orNull(form.currency.toUpperCase());
  if ((amount === null) !== (currency === null))
    return "Enter the price and its currency together.";
  if (amount !== null && !/^\d+(\.\d{1,2})?$/.test(amount)) return "Enter the price like 1250.00.";
  if (currency !== null && !/^[A-Z]{3}$/.test(currency)) return "Enter the currency like AED.";
  return {
    flight_date: form.date,
    departure_time: orNull(form.time),
    origin,
    destination,
    airline: orNull(form.airline),
    flight_number: flightNumber,
    booking_reference: orNull(form.bookingReference),
    cabin: orNull(form.cabin),
    passengers: form.passengers
      .split("\n")
      .map((name) => name.trim())
      .filter(Boolean),
    amount: amount === null ? null : Number(amount).toFixed(2),
    currency,
  };
}
