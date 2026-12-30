import { describe, expect, it } from "vitest";

import {
  airlineLine,
  byModeLabel,
  byYear,
  cabPlace,
  documentHref,
  EMPTY_FORM,
  flightBody,
  flightForm,
  flightsLabel,
  formatFlightNumber,
  isPartShare,
  journeyCountLabel,
  journeysLabel,
  modeCountLabel,
  modeLabel,
  NO_FILTERS,
  parseFlight,
  parseTravel,
  personLabel,
  priceLabel,
  routeLabel,
  shareLabel,
  shownPrice,
  spendLabel,
  spendNote,
  spendPercent,
  travelPath,
  travelView,
  withTravelView,
  type Flight,
} from "@/lib/travel";

const raw = {
  id: "f1",
  flight_date: "2024-03-12",
  departure_time: "09:40",
  origin: "DXB",
  destination: "BOM",
  origin_place: { code: "DXB", label: "Dubai", country: "AE" },
  destination_place: { code: "BOM", label: "Mumbai", country: "IN" },
  airline: "Emirates",
  flight_number: "EK500",
  booking_reference: "ABC12D",
  cabin: "Economy",
  passengers: ["SHARMA/ASHA MS", "SHARMA/RAVI MR"],
  people: ["Asha Sharma", "Ravi Sharma"],
  amount: "1200.00",
  currency: "INR",
  amount_aed: "53.00",
  distance_km: 1932,
  source: "auto",
  user_edited: false,
  documents: [
    { id: "d1", filename: "ticket.pdf", doc_kind: "flight_ticket", invoice_id: "i1" },
    { id: "d2", filename: "boarding.png", doc_kind: "travel_record", invoice_id: null },
    {},
  ],
};

function flight(overrides: Partial<Flight> = {}): Flight {
  return { ...(parseFlight(raw) as Flight), ...overrides };
}

describe("parseFlight", () => {
  it("reads a flight", () => {
    const f = parseFlight(raw);
    expect(f).toMatchObject({
      id: "f1",
      date: "2024-03-12",
      time: "09:40",
      from: { code: "DXB", label: "Dubai", country: "AE" },
      people: ["Asha Sharma", "Ravi Sharma"],
      distanceKm: 1932,
      source: "auto",
    });
    expect(f?.documents).toHaveLength(2);
  });

  it("refuses a row without an id or a date", () => {
    expect(parseFlight({ ...raw, id: null })).toBeNull();
    expect(parseFlight({ ...raw, flight_date: "12/03/2024" })).toBeNull();
    expect(parseFlight(null)).toBeNull();
  });
});

describe("parseTravel", () => {
  it("reads totals, years and options, safely", () => {
    const travel = parseTravel({
      flights: [raw, { id: "bad" }],
      totals: { flights: 1, countries: 2, airlines: 1, distance_km: 1932 },
      years: [{ year: 2024, flights: 1 }, { flights: 3 }],
      options: {
        years: [2024],
        people: ["Asha Sharma"],
        airlines: ["Emirates"],
        countries: ["AE"],
      },
    });
    expect(travel.flights).toHaveLength(1);
    expect(travel.totals).toEqual({
      flights: 1,
      countries: 2,
      airlines: 1,
      distanceKm: 1932,
      byMode: { flight: 0, train: 0, bus: 0, cab: 0 },
      spendAed: "0.00",
      priced: 0,
      byPerson: [],
    });
    expect(travel.options.modes).toEqual([]);
    expect(travel.years).toEqual([{ year: 2024, flights: 1 }]);
    expect(travel.options.people).toEqual(["Asha Sharma"]);
    expect(parseTravel(undefined).flights).toEqual([]);
  });

  it("reads the counts by mode and the modes to choose from", () => {
    const travel = parseTravel({
      totals: { flights: 4, by_mode: { flight: 2, train: 1, cab: 1, boat: 9 } },
      options: { modes: ["flight", "train", "boat", "cab"] },
    });
    expect(travel.totals.byMode).toEqual({ flight: 2, train: 1, bus: 0, cab: 1 });
    expect(travel.options.modes).toEqual(["flight", "train", "cab"]);
  });
});

describe("spend and shares", () => {
  it("reads the spend, the priced journeys and each traveller's share", () => {
    const { totals } = parseTravel({
      totals: {
        flights: 4,
        spend_aed: "1250.01",
        priced: 3,
        by_person: [
          { name: "Asha Sharma", journeys: 2, spend_aed: "700.00" },
          { name: "Ravi Sharma", journeys: 2, spend_aed: "500.01" },
          { name: null, journeys: 1, spend_aed: "50.00" },
          { name: "Bad row", journeys: 1 },
        ],
      },
    });
    expect(totals.spendAed).toBe("1250.01");
    expect(totals.priced).toBe(3);
    expect(totals.byPerson).toEqual([
      { name: "Asha Sharma", journeys: 2, spendAed: "700.00" },
      { name: "Ravi Sharma", journeys: 2, spendAed: "500.01" },
      { name: null, journeys: 1, spendAed: "50.00" },
    ]);
    expect(spendLabel(totals)).toBe("AED 1,250.01");
  });

  it("reads a journey's share only when the API sends one", () => {
    expect(flight()).toMatchObject({ shareAmount: null, shareAed: null });
    const shared = parseFlight({ ...raw, share_amount: "600.00", share_aed: "26.50" });
    expect(shared).toMatchObject({ shareAmount: "600.00", shareAed: "26.50" });
  });

  it("shows the traveller's share in place of the price", () => {
    const whole = flight();
    expect(shownPrice(whole)).toBe(whole);
    expect(isPartShare(whole)).toBe(false);
    const shared = flight({ shareAmount: "600.00", shareAed: "26.50" });
    expect(shownPrice(shared)).toEqual({ amount: "600.00", currency: "INR", amountAed: "26.50" });
    expect(priceLabel(shownPrice(shared))).toBe("AED 26.50 · ₹600");
    expect(isPartShare(shared)).toBe(true);
    // Travelling alone: the share is the whole price.
    expect(isPartShare(flight({ shareAmount: "1200.00", shareAed: "53.00" }))).toBe(false);
  });

  it("labels a share, a traveller and a count of journeys", () => {
    expect(shareLabel("Asha Sharma")).toBe("Asha Sharma's share");
    expect(personLabel("Asha Sharma")).toBe("Asha Sharma");
    expect(personLabel(null)).toBe("Not known");
    expect(journeyCountLabel(1)).toBe("1 journey");
    expect(journeyCountLabel(3)).toBe("3 journeys");
  });

  it("says whose share the spend is and how many journeys have a price", () => {
    expect(spendNote({ flights: 5, priced: 5 }, "")).toBeNull();
    expect(spendNote({ flights: 5, priced: 2 }, "")).toBe("2 of 5 journeys have a price");
    expect(spendNote({ flights: 5, priced: 1 }, "")).toBe("1 of 5 journeys has a price");
    expect(spendNote({ flights: 2, priced: 2 }, "Asha Sharma")).toBe("Asha Sharma's share");
    expect(spendNote({ flights: 2, priced: 1 }, "Asha Sharma")).toBe(
      "Asha Sharma's share · 1 of 2 journeys has a price",
    );
  });

  it("sizes each traveller's bar against the largest share", () => {
    const rows = [
      { name: "Asha Sharma", journeys: 2, spendAed: "700.00" },
      { name: "Ravi Sharma", journeys: 2, spendAed: "350.00" },
      { name: null, journeys: 1, spendAed: "0.00" },
    ];
    expect(rows.map((row) => spendPercent(row, rows))).toEqual([100, 50, 0]);
    expect(spendPercent(rows[2], [rows[2]])).toBe(0);
  });
});

describe("modes", () => {
  const train = {
    ...raw,
    id: "t1",
    mode: "train",
    origin: "NDLS",
    destination: "BBS",
    origin_place: { code: "NDLS", label: "Delhi", country: "IN" },
    destination_place: { code: "BBS", label: "Bhubaneswar", country: "IN" },
    airline: "Indian Railways",
    flight_number: "12802",
  };
  const cab = {
    ...raw,
    id: "c1",
    mode: "cab",
    city: "Dubai",
    city_place: { code: null, label: "Dubai", country: "AE" },
    origin: "Marina Mall",
    destination: "Airport Terminal 3",
    origin_place: { code: null, label: "Marina Mall", country: null },
    destination_place: { code: null, label: "Airport Terminal 3", country: null },
    airline: "Uber",
    flight_number: null,
  };

  it("reads a journey's mode, and an unknown or missing one as a flight", () => {
    expect(parseFlight(raw)).toMatchObject({ mode: "flight", city: null, cityPlace: null });
    expect(parseFlight({ ...raw, mode: "boat" })?.mode).toBe("flight");
    expect(parseFlight(train)?.mode).toBe("train");
    expect(parseFlight(cab)).toMatchObject({ mode: "cab", city: "Dubai" });
  });

  it("shows a train by its station codes and its number as printed", () => {
    const journey = parseFlight(train) as Flight;
    expect(routeLabel(journey)).toBe("Delhi NDLS → Bhubaneswar BBS");
    expect(airlineLine(journey)).toBe("Indian Railways · 12802");
  });

  it("shows a cab ride by its city, then pickup and drop-off", () => {
    const ride = parseFlight(cab) as Flight;
    expect(routeLabel(ride)).toBe("Dubai · Marina Mall → Airport Terminal 3");
    expect(airlineLine(ride)).toBe("Uber");
    const bare = parseFlight({
      ...cab,
      city: null,
      city_place: { code: null, label: null, country: "AE" },
      origin: null,
      destination: null,
      origin_place: {},
      destination_place: {},
    }) as Flight;
    expect(cabPlace(bare)).toBe("UAE");
    expect(routeLabel(bare)).toBe("UAE");
    expect(routeLabel({ ...bare, cityPlace: null })).toBe("Cab ride");
  });

  it("names and counts modes", () => {
    expect(modeLabel("bus")).toBe("Buses");
    expect(modeCountLabel("cab", 1)).toBe("1 cab ride");
    expect(modeCountLabel("bus", 2)).toBe("2 buses");
    expect(byModeLabel({ flight: 3, train: 1, bus: 0, cab: 2 })).toBe(
      "3 flights · 1 train · 2 cab rides",
    );
    expect(journeysLabel(["flight", "flight"])).toBe("2 flights");
    expect(journeysLabel(["flight", "train"])).toBe("2 journeys");
    expect(journeysLabel(["cab"])).toBe("1 journey");
  });
});

describe("travelPath", () => {
  it("leaves empty filters out", () => {
    expect(travelPath(NO_FILTERS)).toBe("/flights");
    expect(travelPath({ ...NO_FILTERS, year: "2024", person: "Asha Sharma", country: "AE" })).toBe(
      "/flights?year=2024&person=Asha+Sharma&country=AE",
    );
    expect(travelPath({ ...NO_FILTERS, mode: "train" })).toBe("/flights?mode=train");
  });
});

describe("the list or the map", () => {
  it("reads the view from the page URL, the list by default", () => {
    expect(travelView(new URLSearchParams(""))).toBe("list");
    expect(travelView(new URLSearchParams("view=map"))).toBe("map");
    expect(travelView(new URLSearchParams("view=globe"))).toBe("list");
  });

  it("puts the view in the URL and keeps what else is there", () => {
    const sorted = new URLSearchParams("sort=price&dir=desc");
    expect(withTravelView(sorted, "map")).toBe("sort=price&dir=desc&view=map");
    expect(withTravelView(new URLSearchParams("view=map&sort=price"), "list")).toBe("sort=price");
    expect(withTravelView(new URLSearchParams(""), "list")).toBe("");
  });
});

describe("places", () => {
  it("reads a place's coordinates, or none when they aren't a real position", () => {
    const placed = parseFlight({
      ...raw,
      origin_place: { code: "DXB", label: "Dubai", country: "AE", lat: 25.2528, lon: 55.3644 },
      destination_place: { code: null, label: "Nowhere", country: null, lat: 95, lon: 10 },
    });
    expect(placed?.from).toMatchObject({ lat: 25.2528, lon: 55.3644 });
    expect(placed?.to).toMatchObject({ lat: null, lon: null });
    expect(flight().from).toMatchObject({ lat: null, lon: null });
  });
});

describe("byYear", () => {
  it("groups by year, newest first, keeping the order inside a year", () => {
    const groups = byYear([
      flight({ id: "a", date: "2024-05-01" }),
      flight({ id: "b", date: "2019-01-02" }),
      flight({ id: "c", date: "2024-01-01" }),
    ]);
    expect(groups.map((g) => g.year)).toEqual([2024, 2019]);
    expect(groups[0].flights.map((f) => f.id)).toEqual(["a", "c"]);
  });
});

describe("labels", () => {
  it("shows the route by city with its code", () => {
    expect(routeLabel(flight())).toBe("Dubai DXB → Mumbai BOM");
    const unknown = flight({
      from: { code: null, label: "Kandla", country: null, lat: null, lon: null },
      origin: "Kandla",
    });
    expect(routeLabel(unknown)).toBe("Kandla → Mumbai BOM");
  });

  it("shows the airline and flight number", () => {
    expect(formatFlightNumber("EK500")).toBe("EK 500");
    expect(formatFlightNumber("6E2134")).toBe("6E 2134");
    expect(airlineLine(flight())).toBe("Emirates · EK 500");
    expect(airlineLine(flight({ airline: null, flightNumber: null }))).toBe("—");
  });

  it("shows AED first, or that the price isn't known", () => {
    expect(priceLabel(flight())).toMatch(/^AED 53\.00 · /);
    expect(priceLabel(flight({ amount: null, currency: null }))).toBe("Not known");
  });

  it("counts flights", () => {
    expect(flightsLabel(1)).toBe("1 flight");
    expect(flightsLabel(3)).toBe("3 flights");
  });

  it("opens a ticket's invoice, and a boarding pass as a document", () => {
    const [ticket, pass] = flight().documents;
    expect(documentHref(ticket)).toBe("/invoices/i1");
    expect(documentHref(pass)).toBe("/upload?doc=d2");
  });
});

describe("flightBody", () => {
  it("needs a date and a flight number or a route", () => {
    expect(flightBody(EMPTY_FORM)).toBe("Enter the date of the flight.");
    expect(flightBody({ ...EMPTY_FORM, date: "2024-03-12", origin: "DXB" })).toBe(
      "Enter the flight number, or where it flew from and to.",
    );
  });

  it("needs the price and its currency together", () => {
    const base = { ...EMPTY_FORM, date: "2024-03-12", flightNumber: "ek 500" };
    expect(flightBody({ ...base, amount: "100" })).toBe(
      "Enter the price and its currency together.",
    );
    expect(flightBody({ ...base, amount: "1,250.5", currency: "aed" })).toMatchObject({
      flight_number: "EK 500",
      amount: "1250.50",
      currency: "AED",
    });
  });

  it("asks a train or bus for its route, and a cab for nothing but its date", () => {
    const base = { ...EMPTY_FORM, date: "2025-03-01" };
    expect(flightBody({ ...EMPTY_FORM, mode: "train" })).toBe("Enter the date of the journey.");
    expect(flightBody({ ...base, mode: "train", origin: "NDLS" })).toBe(
      "Enter where it went from and to.",
    );
    expect(flightBody({ ...base, mode: "cab" })).toMatchObject({ mode: "cab", city: null });
    expect(
      flightBody({
        ...base,
        mode: "train",
        origin: "NDLS",
        destination: "BBS",
        flightNumber: "12802",
      }),
    ).toMatchObject({ mode: "train", flight_number: "12802", city: null });
    // A bus has no number and only a cab has a city, whatever the form still holds.
    expect(
      flightBody({
        ...base,
        mode: "bus",
        origin: "Dubai",
        destination: "Abu Dhabi",
        flightNumber: "EK 1",
        city: "Dubai",
      }),
    ).toMatchObject({ mode: "bus", flight_number: null, city: null });
    expect(flightBody({ ...base, mode: "cab", city: "Dubai" })).toMatchObject({
      mode: "cab",
      city: "Dubai",
      origin: null,
    });
  });

  it("reads travellers one per line, and round-trips a flight", () => {
    const body = flightBody(flightForm(flight()));
    expect(body).toMatchObject({
      flight_date: "2024-03-12",
      departure_time: "09:40",
      flight_number: "EK 500",
      passengers: ["SHARMA/ASHA MS", "SHARMA/RAVI MR"],
      amount: "1200.00",
      currency: "INR",
    });
  });
});
