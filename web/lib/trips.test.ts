import { describe, expect, it } from "vitest";

import {
  dateRange,
  daysLabel,
  invoiceTripPath,
  itemAmount,
  itemsLabel,
  parseInvoiceTrip,
  parseTripDetail,
  parseTrips,
  splitShares,
  tripHref,
  tripPath,
  tripTitle,
} from "@/lib/trips";

const TRIP = {
  id: "t1",
  name: null,
  destination: "Mumbai",
  destination_country: "IN",
  start_date: "2026-01-14",
  end_date: "2026-01-17",
  total: { aed: "2507.63", display: "56984.32" },
  flights: { aed: "1290.00", display: "29318.18" },
  hotel: { aed: "1147.50", display: "26079.55" },
  local: { aed: "70.13", display: null },
  items: 4,
  not_converted: 0,
};

describe("parsing", () => {
  it("reads the list, keeping amounts as strings", () => {
    const parsed = parseTrips({ display_currency: "INR", trips: [TRIP] });
    expect(parsed.displayCurrency).toBe("INR");
    const [trip] = parsed.trips;
    expect(trip).toMatchObject({
      id: "t1",
      name: null,
      destination: "Mumbai",
      destinationCountry: "IN",
      startDate: "2026-01-14",
      endDate: "2026-01-17",
      items: 4,
      notConverted: 0,
    });
    expect(trip.total).toEqual({ aed: "2507.63", display: "56984.32" });
    expect(trip.local).toEqual({ aed: "70.13", display: null });
  });

  it("reads a trip's items, with unknown roles as local", () => {
    const detail = parseTripDetail({
      display_currency: "AED",
      trip: TRIP,
      items: [
        {
          invoice_id: "i1",
          role: "hotel",
          date: "2025-12-31",
          merchant: "Trident",
          doc_kind: "hotel_booking",
          currency: "INR",
          amount: "27000.00",
          amount_aed: { aed: "1147.50", display: "1147.50" },
          removed: false,
        },
        { invoice_id: "i2", role: "boat", amount_aed: null, removed: true },
        { id: "t1", invoice_id: null, role: "local", merchant: "Meru Cabs", removed: false },
      ],
    });
    expect(detail.items[0]).toMatchObject({ role: "hotel", merchant: "Trident", removed: false });
    expect(detail.items[1]).toMatchObject({ role: "local", amountAed: null, removed: true });
    expect(detail.items[2]).toMatchObject({ id: "t1", invoiceId: null });
  });

  it("reads the trip an invoice is on", () => {
    expect(parseInvoiceTrip({ trip: null, removed: false })).toEqual({
      trip: null,
      removed: false,
    });
    expect(parseInvoiceTrip({ trip: TRIP, removed: true }).trip?.destination).toBe("Mumbai");
  });

  it("tolerates a broken body", () => {
    expect(parseTrips(null)).toEqual({ displayCurrency: "AED", trips: [] });
  });
});

describe("labels", () => {
  it("writes the dates short", () => {
    expect(dateRange("2026-01-14", "2026-01-17", 2026)).toBe("14–17 Jan");
    expect(dateRange("2026-01-30", "2026-02-02", 2026)).toBe("30 Jan – 2 Feb");
    expect(dateRange("2026-01-15", "2026-01-15", 2026)).toBe("15 Jan");
    expect(dateRange("2026-01-14", "2026-01-17", 2027)).toBe("14–17 Jan 2026");
    expect(dateRange("2025-12-28", "2026-01-03", 2026)).toBe("28 Dec 2025 – 3 Jan 2026");
    expect(dateRange("bad", "2026-01-03", 2026)).toBe("");
  });

  it("names a trip by the user's name, else its destination and dates", () => {
    const ref = {
      id: "t1",
      name: null,
      destination: "Mumbai",
      startDate: "2026-01-14",
      endDate: "2026-01-17",
    };
    expect(tripTitle(ref, 2026)).toBe("Mumbai, 14–17 Jan");
    expect(tripTitle({ ...ref, name: "Diwali" }, 2026)).toBe("Diwali");
    expect(tripTitle({ ...ref, destination: null }, 2026)).toBe("Trip, 14–17 Jan");
  });

  it("counts days and items", () => {
    expect(daysLabel("2026-01-14", "2026-01-17")).toBe("4 days");
    expect(daysLabel("2026-01-14", "2026-01-14")).toBe("1 day");
    const [trip] = parseTrips({ trips: [TRIP] }).trips;
    expect(itemsLabel(trip)).toBe("4 items");
    expect(itemsLabel({ ...trip, items: 1, notConverted: 1 })).toBe("1 item · 1 not converted yet");
  });

  it("splits the total into whole percent, ignoring negative parts", () => {
    const [trip] = parseTrips({ trips: [TRIP] }).trips;
    expect(splitShares(trip)).toEqual({ flight: 51, hotel: 46, local: 3 });
    const refunded = { ...trip, hotel: { aed: "-100.00", display: null } };
    expect(splitShares(refunded).hotel).toBe(0);
    const zero = { aed: "0.00", display: null };
    expect(splitShares({ ...trip, flights: zero, hotel: zero, local: zero })).toEqual({
      flight: 0,
      hotel: 0,
      local: 0,
    });
  });

  it("shows AED first with the printed amount next to it", () => {
    const [item] = parseTripDetail({
      trip: TRIP,
      items: [
        {
          invoice_id: "i1",
          role: "hotel",
          currency: "INR",
          amount: "27000.00",
          amount_aed: { aed: "1147.50", display: "1147.50" },
        },
      ],
    }).items;
    const shown = itemAmount(item, "AED");
    expect(shown.indexOf("AED")).toBeLessThan(shown.indexOf("27,000"));
  });

  it("builds paths", () => {
    expect(tripPath("a b")).toBe("/trips/a%20b");
    expect(tripHref("t1")).toBe("/insights/trips/t1");
    expect(invoiceTripPath("i1")).toBe("/trips/for-invoice/i1");
  });
});
