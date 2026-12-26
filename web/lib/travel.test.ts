import { describe, expect, it } from "vitest";

import {
  airlineLine,
  byYear,
  documentHref,
  EMPTY_FORM,
  flightBody,
  flightForm,
  flightsLabel,
  formatFlightNumber,
  parseFlight,
  parseTravel,
  priceLabel,
  routeLabel,
  travelPath,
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
    expect(travel.totals).toEqual({ flights: 1, countries: 2, airlines: 1, distanceKm: 1932 });
    expect(travel.years).toEqual([{ year: 2024, flights: 1 }]);
    expect(travel.options.people).toEqual(["Asha Sharma"]);
    expect(parseTravel(undefined).flights).toEqual([]);
  });
});

describe("travelPath", () => {
  it("leaves empty filters out", () => {
    expect(travelPath({ year: "", person: "", airline: "", country: "" })).toBe("/flights");
    expect(travelPath({ year: "2024", person: "Asha Sharma", airline: "", country: "AE" })).toBe(
      "/flights?year=2024&person=Asha+Sharma&country=AE",
    );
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
      from: { code: null, label: "Kandla", country: null },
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
