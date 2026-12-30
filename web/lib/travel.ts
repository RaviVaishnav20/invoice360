// Travel (S-34.20): every flight the user has taken, and from S-34.35 every train, bus and cab
// journey (`mode`). The API's answer, read safely, and how each journey is shown: its route by
// city with the airport or station code, its airline or operator and number, its travellers and
// its price (AED first, the original currency next to it). From S-34.36 the totals carry the spend
// and each traveller's share of it, and with the Traveller filter on each journey carries that
// person's share of its price. From S-34.37 each place carries its coordinates, for the map view.

import { formatMoney, formatTotal } from "@/lib/invoices";
import { countryLabel } from "@/lib/overview";

export const FLIGHTS_PATH = "/flights";
export const TRAVEL_HREF = "/travel";

export type Place = {
  code: string | null;
  label: string | null;
  country: string | null;
  /** Where it is, for the map (S-34.37); null when the app doesn't know the place. */
  lat: number | null;
  lon: number | null;
};

export type FlightDocument = {
  id: string;
  filename: string | null;
  docKind: string | null;
  invoiceId: string | null;
};

export const MODES = ["flight", "train", "bus", "cab"] as const;
export type Mode = (typeof MODES)[number];

const isMode = (v: unknown): v is Mode => MODES.includes(v as Mode);

export type Flight = {
  id: string;
  mode: Mode;
  /** A cab ride's city as printed, and where that is. */
  city: string | null;
  cityPlace: Place | null;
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
  /** The filtered traveller's share of the price; null with no Traveller filter. */
  shareAmount: string | null;
  shareAed: string | null;
  distanceKm: number | null;
  source: "auto" | "user";
  documents: FlightDocument[];
};

export type TravelTotals = {
  /** Journeys of every mode. */
  flights: number;
  countries: number;
  airlines: number;
  distanceKm: number;
  byMode: Record<Mode, number>;
  /** In AED, over the filtered list; the filtered traveller's share with a Traveller filter. */
  spendAed: string;
  /** Journeys with a price in AED. */
  priced: number;
  /** Each traveller's journeys and share, most spend first. */
  byPerson: PersonSpend[];
};

/** `name` is null for journeys with no traveller named. */
export type PersonSpend = { name: string | null; journeys: number; spendAed: string };

export type Travel = {
  flights: Flight[];
  totals: TravelTotals;
  years: { year: number; flights: number }[];
  options: {
    years: number[];
    people: string[];
    airlines: string[];
    countries: string[];
    modes: Mode[];
  };
};

export type TravelFilters = {
  year: string;
  person: string;
  airline: string;
  country: string;
  mode: string;
};

export const NO_FILTERS: TravelFilters = {
  year: "",
  person: "",
  airline: "",
  country: "",
  mode: "",
};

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
  const degrees = (v: unknown, most: number): number | null =>
    typeof v === "number" && Number.isFinite(v) && Math.abs(v) <= most ? v : null;
  const lat = degrees(r.lat, 90);
  const lon = degrees(r.lon, 180);
  const placed = lat !== null && lon !== null;
  return {
    code: text(r.code),
    label: text(r.label),
    country: text(r.country),
    lat: placed ? lat : null,
    lon: placed ? lon : null,
  };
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
    mode: isMode(r.mode) ? r.mode : "flight",
    city: text(r.city),
    cityPlace: r.city_place ? parsePlace(r.city_place) : null,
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
    shareAmount: decimal(r.share_amount),
    shareAed: decimal(r.share_aed),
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
      byMode: {
        flight: count(obj(totals.by_mode).flight),
        train: count(obj(totals.by_mode).train),
        bus: count(obj(totals.by_mode).bus),
        cab: count(obj(totals.by_mode).cab),
      },
      spendAed: decimal(totals.spend_aed) ?? "0.00",
      priced: count(totals.priced),
      byPerson: Array.isArray(totals.by_person)
        ? totals.by_person.flatMap((p) => {
            const spendAed = decimal(obj(p).spend_aed);
            return spendAed === null
              ? []
              : [{ name: text(obj(p).name), journeys: count(obj(p).journeys), spendAed }];
          })
        : [],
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
      modes: Array.isArray(options.modes) ? options.modes.filter(isMode) : [],
    },
  };
}

/** The API path for these filters; empty ones are left out. */
export function travelPath(filters: TravelFilters): string {
  const query = new URLSearchParams();
  for (const key of ["year", "person", "airline", "country", "mode"] as const) {
    if (filters[key]) query.set(key, filters[key]);
  }
  const qs = query.toString();
  return qs ? `${FLIGHTS_PATH}?${qs}` : FLIGHTS_PATH;
}

export type TravelView = "list" | "map";

/** The view the page URL asks for: the list unless it says `view=map` (S-34.37). */
export function travelView(params: URLSearchParams): TravelView {
  return params.get("view") === "map" ? "map" : "list";
}

/** The page's query string with the view in it; the list is the URL without one. */
export function withTravelView(params: URLSearchParams, view: TravelView): string {
  const next = new URLSearchParams(params.toString());
  if (view === "map") next.set("view", "map");
  else next.delete("view");
  return next.toString();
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

/** Where a cab ride was: its city, else the country of its receipt, else null. */
export function cabPlace(flight: Pick<Flight, "city" | "cityPlace">): string | null {
  const place = flight.cityPlace;
  return place?.label ?? flight.city ?? (place?.country ? countryLabel(place.country) : null);
}

type Routed = Pick<Flight, "from" | "to" | "origin" | "destination"> &
  Partial<Pick<Flight, "mode" | "city" | "cityPlace">>;

/**
 * "Dubai DXB → Mumbai BOM". The code shows only when it isn't the name already. A cab ride is
 * "Dubai · Marina Mall → Airport Terminal 3", or its city alone, or "Cab ride".
 */
export function routeLabel(flight: Routed): string {
  const one = (place: Place, printed: string | null) => {
    const name = placeName(place, printed);
    return place.code && place.code !== name ? `${name} ${place.code}` : name;
  };
  const route = `${one(flight.from, flight.origin)} → ${one(flight.to, flight.destination)}`;
  if (flight.mode !== "cab") return route;
  const where = cabPlace({ city: flight.city ?? null, cityPlace: flight.cityPlace ?? null });
  const routed = flight.origin !== null || flight.destination !== null;
  return [where, routed ? route : null].filter(Boolean).join(" · ") || "Cab ride";
}

/** "EK501" → "EK 501", for reading. */
export function formatFlightNumber(value: string | null): string | null {
  if (!value) return null;
  const match = /^([0-9A-Z]{2})(\d{1,4}[A-Z]?)$/.exec(value);
  return match ? `${match[1]} ${match[2]}` : value;
}

/**
 * "Emirates · EK 501", or whichever of the two is known. A train's number is shown as printed
 * ("Indian Railways · 12951").
 */
export function airlineLine(
  flight: Pick<Flight, "airline" | "flightNumber"> & Partial<Pick<Flight, "mode">>,
): string {
  const number =
    (flight.mode ?? "flight") === "flight"
      ? formatFlightNumber(flight.flightNumber)
      : flight.flightNumber;
  return [flight.airline, number].filter(Boolean).join(" · ") || "—";
}

/** The price, AED first; "Not known" when no document gave one. */
export function priceLabel(flight: Pick<Flight, "amount" | "currency" | "amountAed">): string {
  if (flight.amount === null || !flight.currency) return "Not known";
  return formatTotal(flight.amount, flight.currency, flight.amountAed);
}

type Priced = Pick<Flight, "amount" | "currency" | "amountAed">;

/** The price to show for a journey: the filtered traveller's share when there is one. */
export function shownPrice(flight: Priced & Pick<Flight, "shareAmount" | "shareAed">): Priced {
  if (flight.shareAmount === null) return flight;
  return { amount: flight.shareAmount, currency: flight.currency, amountAed: flight.shareAed };
}

/** True when the share shown is less than the journey's price: someone else travelled too. */
export function isPartShare(flight: Pick<Flight, "amount" | "shareAmount">): boolean {
  return flight.shareAmount !== null && flight.shareAmount !== flight.amount;
}

/** "Asha Example's share". */
export function shareLabel(person: string): string {
  return `${person}'s share`;
}

/** A traveller in the breakdown; journeys with nobody named are "Not known". */
export function personLabel(name: string | null): string {
  return name ?? "Not known";
}

/** "1 journey", "3 journeys". */
export function journeyCountLabel(count: number): string {
  return `${count} ${count === 1 ? "journey" : "journeys"}`;
}

/** "AED 1,250.01": the spend over the filtered journeys. */
export function spendLabel(totals: Pick<TravelTotals, "spendAed">): string {
  return formatMoney(totals.spendAed, "AED");
}

/**
 * Under the spend: whose share it is, and how many journeys it covers when some have no price.
 * "Asha Example's share · 2 of 5 journeys have a price", or null when there is nothing to say.
 */
export function spendNote(
  totals: Pick<TravelTotals, "flights" | "priced">,
  person: string,
): string | null {
  const covered =
    totals.priced < totals.flights
      ? `${totals.priced} of ${journeyCountLabel(totals.flights)} ${totals.priced === 1 ? "has" : "have"} a price`
      : null;
  return [person ? shareLabel(person) : null, covered].filter(Boolean).join(" · ") || null;
}

/** How wide a traveller's bar is, in percent of the widest. */
export function spendPercent(row: PersonSpend, rows: readonly PersonSpend[]): number {
  const most = Math.max(...rows.map((r) => Number(r.spendAed)), 0);
  return most > 0 ? Math.round((Number(row.spendAed) / most) * 100) : 0;
}

/** "12,345 km". */
export function formatDistance(km: number): string {
  return `${km.toLocaleString("en-GB")} km`;
}

/** "1 flight", "3 flights". */
export function flightsLabel(count: number): string {
  return `${count} ${count === 1 ? "flight" : "flights"}`;
}

const MODE_WORDS: Record<Mode, [one: string, many: string]> = {
  flight: ["flight", "flights"],
  train: ["train", "trains"],
  bus: ["bus", "buses"],
  cab: ["cab ride", "cab rides"],
};

/** "Flights", "Trains", "Buses", "Cabs": a mode in the filter. */
export function modeLabel(mode: Mode): string {
  return { flight: "Flights", train: "Trains", bus: "Buses", cab: "Cabs" }[mode];
}

/** "Flight", "Train", "Bus", "Cab": one journey's mode. */
export function modeName(mode: Mode): string {
  return { flight: "Flight", train: "Train", bus: "Bus", cab: "Cab" }[mode];
}

/** "3 flights", "1 train", "2 cab rides". */
export function modeCountLabel(mode: Mode, count: number): string {
  return `${count} ${MODE_WORDS[mode][count === 1 ? 0 : 1]}`;
}

/** "3 flights" when every one is a flight, else "5 journeys". */
export function journeysLabel(modes: readonly Mode[]): string {
  const count = modes.length;
  if (modes.every((mode) => mode === "flight")) return flightsLabel(count);
  return `${count} ${count === 1 ? "journey" : "journeys"}`;
}

/** "3 flights · 1 train · 2 cab rides": the modes that have any, in order. */
export function byModeLabel(byMode: Record<Mode, number>): string {
  return MODES.filter((mode) => byMode[mode] > 0)
    .map((mode) => modeCountLabel(mode, byMode[mode]))
    .join(" · ");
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
  mode: Mode;
  city: string;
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
  mode: "flight",
  city: "",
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
    mode: flight.mode,
    city: flight.city ?? "",
    date: flight.date,
    time: flight.time ?? "",
    origin: flight.origin ?? "",
    destination: flight.destination ?? "",
    airline: flight.airline ?? "",
    flightNumber:
      (flight.mode === "flight" ? formatFlightNumber(flight.flightNumber) : flight.flightNumber) ??
      "",
    bookingReference: flight.bookingReference ?? "",
    cabin: flight.cabin ?? "",
    passengers: flight.passengers.join("\n"),
    amount: flight.amount ?? "",
    currency: flight.currency ?? "",
  };
}

export type FlightBody = {
  mode: Mode;
  city: string | null;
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
  const { mode } = form;
  if (!ISO_DATE.test(form.date)) {
    return mode === "flight" ? "Enter the date of the flight." : "Enter the date of the journey.";
  }
  if (form.time && !/^([01]\d|2[0-3]):[0-5]\d$/.test(form.time)) return "Enter the time as HH:MM.";
  // A bus and a cab have no number; a train's is kept as typed.
  const typed = mode === "flight" || mode === "train" ? orNull(form.flightNumber) : null;
  const flightNumber = typed && mode === "flight" ? typed.toUpperCase() : typed;
  const origin = orNull(form.origin);
  const destination = orNull(form.destination);
  const city = mode === "cab" ? orNull(form.city) : null;
  const routed = origin !== null && destination !== null;
  if (mode === "flight" && !flightNumber && !routed) {
    return "Enter the flight number, or where it flew from and to.";
  }
  if ((mode === "train" || mode === "bus") && !routed) return "Enter where it went from and to.";
  const amount = orNull(form.amount.replace(/,/g, ""));
  const currency = orNull(form.currency.toUpperCase());
  if ((amount === null) !== (currency === null))
    return "Enter the price and its currency together.";
  if (amount !== null && !/^\d+(\.\d{1,2})?$/.test(amount)) return "Enter the price like 1250.00.";
  if (currency !== null && !/^[A-Z]{3}$/.test(currency)) return "Enter the currency like AED.";
  return {
    mode,
    city,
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
