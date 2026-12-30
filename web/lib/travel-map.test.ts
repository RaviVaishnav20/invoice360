import { describe, expect, it } from "vitest";

import { parseFlight, type Flight, type Place } from "@/lib/travel";
import {
  arcPath,
  cityRadius,
  clampView,
  fitView,
  framePadding,
  labelledPlaces,
  mapData,
  minScale,
  onScreen,
  project,
  routePaths,
  routeWidth,
  viewBetween,
  WORLD,
  zoomAt,
  type MapPlace,
  type Point,
  type Size,
} from "@/lib/travel-map";

const DXB: Place = { code: "DXB", label: "Dubai", country: "AE", lat: 25.2528, lon: 55.3644 };
const BOM: Place = { code: "BOM", label: "Mumbai", country: "IN", lat: 19.0887, lon: 72.8679 };
const LHR: Place = { code: "LHR", label: "London", country: "GB", lat: 51.4706, lon: -0.4619 };
const DELHI: Place = { code: "NDLS", label: "Delhi", country: "IN", lat: 28.6519, lon: 77.2315 };
const JAIPUR: Place = { code: null, label: "Jaipur", country: "IN", lat: 26.9196, lon: 75.7878 };
const DUBAI: Place = { code: null, label: "Dubai", country: "AE", lat: 25.0772, lon: 55.3093 };
const NOWHERE: Place = { code: null, label: "Xyzzy Halt", country: null, lat: null, lon: null };

let made = 0;
function journey(from: Place, to: Place, overrides: Partial<Flight> = {}): Flight {
  made += 1;
  const base = parseFlight({ id: `f${made}`, flight_date: "2024-03-12" }) as Flight;
  return { ...base, from, to, ...overrides };
}

const cab = (city: Place | null, overrides: Partial<Flight> = {}): Flight =>
  journey(NOWHERE, NOWHERE, { mode: "cab", cityPlace: city, ...overrides });

const SIZE: Size = { width: 960, height: 560 };

describe("mapData", () => {
  it("adds journeys both ways into one route, with its travellers and spend", () => {
    const data = mapData([
      journey(DXB, BOM, { people: ["Asha Sharma", "Ravi Sharma"], amountAed: "1000.01" }),
      journey(BOM, DXB, { people: ["Asha Sharma"], amountAed: "499.99" }),
      journey(DXB, BOM, { people: ["Asha Sharma"] }), // no price
      journey(DXB, LHR, { people: ["Ravi Sharma"], amountAed: "2100.00" }),
    ]);
    expect(data.routes).toHaveLength(2);
    // The most travelled route comes last, so it is drawn on top.
    const [london, mumbai] = data.routes;
    expect(mumbai).toMatchObject({
      mode: "flight",
      journeys: 3,
      priced: 2,
      spendAed: "1500.00",
      people: ["Asha Sharma", "Ravi Sharma"],
    });
    expect([mumbai.a.code, mumbai.b.code].sort()).toEqual(["BOM", "DXB"]);
    expect(london).toMatchObject({ journeys: 1, priced: 1, spendAed: "2100.00" });
    expect(data.places.map((p) => [p.code, p.journeys])).toEqual([
      ["DXB", 4],
      ["BOM", 3],
      ["LHR", 1],
    ]);
    expect(data.countries).toEqual(["AE", "GB", "IN"]);
    expect(data.unplaced).toBe(0);
    expect(data.points).toHaveLength(3);
  });

  it("keeps the modes of one pair of places apart", () => {
    const data = mapData([
      journey(DELHI, JAIPUR, { mode: "train" }),
      journey(JAIPUR, DELHI, { mode: "bus" }),
      journey(DELHI, JAIPUR, { mode: "train" }),
    ]);
    expect(data.routes.map((r) => [r.mode, r.journeys])).toEqual([
      ["bus", 1],
      ["train", 2],
    ]);
    expect(data.places).toHaveLength(2);
  });

  it("adds a traveller's shares, not the whole prices, when the API sends shares", () => {
    const data = mapData([
      journey(DXB, BOM, {
        amount: "1000.01",
        amountAed: "1000.01",
        shareAmount: "500.01",
        shareAed: "500.01",
      }),
      journey(DXB, BOM, {
        amount: "0.10",
        amountAed: "0.10",
        shareAmount: "0.05",
        shareAed: "0.05",
      }),
    ]);
    expect(data.routes[0].spendAed).toBe("500.06");
  });

  it("gathers cab rides into one bubble for each city", () => {
    const data = mapData([
      cab(DUBAI, { people: ["Asha Sharma"], amountAed: "42.50" }),
      cab(DUBAI, { amountAed: "18.25" }),
      cab(JAIPUR),
      cab({ code: null, label: null, country: "AE", lat: null, lon: null }), // only its country
      cab(null),
    ]);
    expect(data.routes).toEqual([]);
    expect(data.places).toEqual([]);
    expect(data.cities.map((c) => [c.label, c.journeys, c.spendAed])).toEqual([
      ["Dubai", 2, "60.75"],
      ["Jaipur", 1, "0.00"],
    ]);
    expect(data.cities[0].people).toEqual(["Asha Sharma"]);
    expect(data.unplaced).toBe(2);
    expect(data.countries).toEqual(["AE", "IN"]);
  });

  it("counts a journey with a place it can't put on the map, and still shows the known end", () => {
    const data = mapData([journey(NOWHERE, DXB), journey(DXB, DXB)]);
    expect(data.unplaced).toBe(1);
    expect(data.routes).toEqual([]);
    expect(data.places.map((p) => p.code)).toEqual(["DXB"]);
  });

  it("is empty for no journeys", () => {
    expect(mapData([])).toEqual({
      routes: [],
      places: [],
      cities: [],
      countries: [],
      unplaced: 0,
      points: [],
    });
  });
});

describe("the projection", () => {
  it("puts east to the right and north to the top, inside the world", () => {
    const [dubai, mumbai, london] = [DXB, BOM, LHR].map((p) => project(p.lat ?? 0, p.lon ?? 0));
    expect(mumbai.x).toBeGreaterThan(dubai.x);
    expect(london.x).toBeLessThan(dubai.x);
    expect(london.y).toBeLessThan(dubai.y);
    for (const point of [dubai, mumbai, london]) {
      expect(point.x).toBeGreaterThan(0);
      expect(point.x).toBeLessThan(WORLD.width);
      expect(point.y).toBeGreaterThan(0);
      expect(point.y).toBeLessThan(WORLD.height);
    }
    expect(project(0, 0).x).toBeCloseTo(WORLD.width / 2);
  });
});

describe("lines", () => {
  it("bows a line towards the top of the map", () => {
    expect(arcPath({ x: 0, y: 100 }, { x: 100, y: 100 }, 0.2)).toBe("M0,100Q50,80 100,100");
    // The same curve whichever way it is drawn.
    expect(arcPath({ x: 100, y: 100 }, { x: 0, y: 100 }, 0.2)).toBe("M100,100Q50,80 0,100");
    expect(arcPath({ x: 0, y: 0 }, { x: 100, y: 0 }, 0)).toBe("M0,0Q50,0 100,0");
  });

  it("draws one line for a route, and two for one across the date line", () => {
    const data = mapData([journey(DXB, BOM)]);
    expect(routePaths(data.routes[0])).toHaveLength(1);
    const tokyo: Place = { code: "HND", label: "Tokyo", country: "JP", lat: 35.55, lon: 139.78 };
    const la: Place = {
      code: "LAX",
      label: "Los Angeles",
      country: "US",
      lat: 33.94,
      lon: -118.41,
    };
    const pacific = routePaths(mapData([journey(tokyo, la)]).routes[0]);
    expect(pacific).toHaveLength(2);
    // One leaves by the left edge, the other by the right.
    expect(Number(/^M(-?[\d.]+)/.exec(pacific[0])?.[1])).toBeLessThan(0);
    expect(Number(/ (-?[\d.]+),[-\d.]+$/.exec(pacific[1])?.[1])).toBeGreaterThan(WORLD.width);
  });

  it("makes a line thicker and a bubble larger the more journeys, up to a limit", () => {
    expect(routeWidth(1)).toBe(2);
    expect(routeWidth(3)).toBe(3.5);
    expect(routeWidth(50)).toBe(6);
    expect(cityRadius(1)).toBeLessThan(cityRadius(9));
    expect(cityRadius(1000)).toBe(22);
  });
});

describe("the view", () => {
  const inFrame = (point: Point, size: Size, padding: number) =>
    point.x >= padding - 0.01 &&
    point.x <= size.width - padding + 0.01 &&
    point.y >= padding - 0.01 &&
    point.y <= size.height - padding + 0.01;

  it("shows the whole world for nothing to draw", () => {
    const view = fitView([], SIZE);
    expect(view).toEqual({ k: 1, x: 0, y: 0 });
    // A tall phone frame: the world is as wide as the frame, in the middle of its height.
    const phone: Size = { width: 360, height: 416 };
    const tall = fitView([], phone);
    expect(tall.k).toBeCloseTo(360 / WORLD.width);
    expect(tall.x).toBeCloseTo(0);
    expect(tall.y).toBeCloseTo((phone.height - WORLD.height * tall.k) / 2);
  });

  it("fits every point inside the frame with room around them", () => {
    const points = [DXB, BOM, LHR].map((p) => project(p.lat ?? 0, p.lon ?? 0));
    for (const size of [SIZE, { width: 360, height: 416 }]) {
      const view = fitView(points, size, 40);
      expect(view.k).toBeGreaterThan(minScale(size));
      for (const point of points) expect(inFrame(onScreen(point, view), size, 40)).toBe(true);
    }
  });

  it("shows journeys across the whole world on a phone, zoomed all the way out", () => {
    const phone: Size = { width: 360, height: 416 };
    const jfk = project(40.64, -73.78);
    const singapore = project(1.36, 103.99);
    const view = fitView([jfk, singapore], phone, framePadding(phone));
    for (const point of [jfk, singapore].map((p) => onScreen(p, view))) {
      expect(point.x).toBeGreaterThan(0);
      expect(point.x).toBeLessThan(phone.width);
      expect(point.y).toBeGreaterThan(0);
      expect(point.y).toBeLessThan(phone.height);
    }
  });

  it("keeps room for the names, the buttons and a phone's card", () => {
    const points = [DXB, BOM, LHR].map((p) => project(p.lat ?? 0, p.lon ?? 0));
    for (const size of [SIZE, { width: 360, height: 416 }]) {
      const pad = framePadding(size);
      const view = fitView(points, size, pad);
      for (const point of points.map((p) => onScreen(p, view))) {
        expect(point.x).toBeGreaterThanOrEqual(pad.left - 0.01);
        expect(point.x).toBeLessThanOrEqual(size.width - pad.right + 0.01);
        expect(point.y).toBeGreaterThanOrEqual(pad.top - 0.01);
        expect(point.y).toBeLessThanOrEqual(size.height - pad.bottom + 0.01);
      }
    }
    // A phone keeps the bottom clear for the card.
    expect(framePadding({ width: 360, height: 416 }).bottom).toBeGreaterThan(
      framePadding(SIZE).bottom,
    );
  });

  it("zooms in further for a smaller region, and to a region around a single place", () => {
    const region = [DELHI, JAIPUR].map((p) => project(p.lat ?? 0, p.lon ?? 0));
    const wide = [DXB, LHR].map((p) => project(p.lat ?? 0, p.lon ?? 0));
    expect(fitView(region, SIZE).k).toBeGreaterThan(fitView(wide, SIZE).k);
    const one = fitView([region[0]], SIZE);
    expect(one.k).toBe(6);
    expect(onScreen(region[0], one).x).toBeCloseTo(SIZE.width / 2);
    expect(onScreen(region[0], one).y).toBeCloseTo(SIZE.height / 2);
  });

  it("never fits closer than its limit, however near two places are", () => {
    const near = [project(25.2, 55.3), project(25.2001, 55.3001)];
    expect(fitView(near, SIZE).k).toBe(24);
  });

  it("keeps the view inside the world and the zoom limits", () => {
    expect(clampView({ k: 0.2, x: 500, y: 500 }, SIZE)).toEqual({ k: 1, x: 0, y: 0 });
    const far = clampView({ k: 1000, x: -1e9, y: 10 }, SIZE);
    expect(far.k).toBe(64);
    expect(far.x).toBe(SIZE.width - WORLD.width * 64);
    expect(far.y).toBe(0);
  });

  it("zooms around a point, which stays where it is", () => {
    const start = { k: 2, x: -400, y: -300 };
    const at = { x: 300, y: 200 };
    const world = { x: (at.x - start.x) / start.k, y: (at.y - start.y) / start.k };
    const zoomed = zoomAt(start, 2, at, SIZE);
    expect(zoomed.k).toBe(4);
    expect(onScreen(world, zoomed).x).toBeCloseTo(at.x);
    expect(onScreen(world, zoomed).y).toBeCloseTo(at.y);
    // Zooming all the way out ends on the whole world.
    expect(zoomAt(start, 0.01, at, SIZE)).toEqual({ k: 1, x: 0, y: 0 });
  });

  it("moves from one view to another, starting and ending exactly on them", () => {
    const from = { k: 1, x: 0, y: 0 };
    const to = { k: 8, x: -4000, y: -1500 };
    expect(viewBetween(from, to, 0, SIZE)).toBe(from);
    expect(viewBetween(from, to, 1, SIZE)).toBe(to);
    const half = viewBetween(from, to, 0.5, SIZE);
    expect(half.k).toBeCloseTo(Math.sqrt(8));
    expect(half.k).toBeGreaterThan(from.k);
    expect(half.k).toBeLessThan(to.k);
  });
});

describe("names on the map", () => {
  const place = (key: string, x: number, y: number, journeys: number): MapPlace => ({
    key,
    label: key,
    code: null,
    country: null,
    lat: 0,
    lon: 0,
    x,
    y,
    journeys,
  });
  const view = { k: 1, x: 0, y: 0 };

  it("names the most travelled place where two names would run into each other", () => {
    const named = labelledPlaces(
      [place("Sharjah", 402, 301, 1), place("Dubai", 400, 300, 9), place("London", 100, 100, 2)],
      view,
      SIZE,
    );
    expect([...named].sort()).toEqual(["Dubai", "London"]);
  });

  it("leaves out a name that would run off the frame, and stops at the most it names", () => {
    expect(labelledPlaces([place("Edge of the map", 950, 300, 5)], view, SIZE).size).toBe(0);
    const many = Array.from({ length: 30 }, (_, n) => place(`P${n}`, 40, 20 + n * 18, 30 - n));
    const named = labelledPlaces(many, view, SIZE, 5);
    expect([...named]).toEqual(["P0", "P1", "P2", "P3", "P4"]);
  });
});
