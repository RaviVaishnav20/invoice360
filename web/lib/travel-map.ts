// The Travel map (S-34.37): what to draw for a list of journeys, and how the view moves.
//
// The journeys the filters leave are added up into routes (one line for each pair of places and
// mode, whichever way it was travelled), the places they touch, and one bubble for each city's
// cab rides. The world is drawn once in a fixed Mercator projection (`WORLD` units); zoom and
// pan are a `View` on top of it (screen = k × world + offset), fitted to whatever is drawn.

import { geoMercator, type GeoProjection } from "d3-geo";

import { shownPrice, type Flight, type Mode, type Place } from "@/lib/travel";

export const WORLD = { width: 960, height: 560 } as const;

// The whole width is 360° of longitude; the height runs from about 80°N to 57°S.
const projection: GeoProjection = geoMercator()
  .scale(WORLD.width / (2 * Math.PI))
  .translate([WORLD.width / 2, 372])
  .clipExtent([
    [0, 0],
    [WORLD.width, WORLD.height],
  ]);

/** The projection the land is drawn in. */
export const worldProjection = (): GeoProjection => projection;

export type Point = { x: number; y: number };

/** A latitude and longitude in world units. */
export function project(lat: number, lon: number): Point {
  const [x, y] = projection([lon, lat]) ?? [0, 0];
  return { x, y };
}

export type MapPlace = Point & {
  key: string;
  label: string;
  code: string | null;
  country: string | null;
  lat: number;
  lon: number;
  /** Journeys that leave from or arrive at it. */
  journeys: number;
};

type Spend = {
  journeys: number;
  /** Journeys with a price in AED. */
  priced: number;
  /** Their prices added up, as "1250.01"; the filtered traveller's share when there is one. */
  spendAed: string;
  people: string[];
};

export type MapRoute = Spend & {
  key: string;
  mode: Exclude<Mode, "cab">;
  a: MapPlace;
  b: MapPlace;
};

/** A city's cab rides. */
export type MapCity = Spend &
  Point & { key: string; label: string; country: string | null; lat: number; lon: number };

export type MapData = {
  routes: MapRoute[];
  places: MapPlace[];
  cities: MapCity[];
  /** Every country a journey touches, as two-letter codes. */
  countries: string[];
  /** Journeys with a place the app can't put on the map. */
  unplaced: number;
  /** Everything drawn, for fitting the view. */
  points: Point[];
};

const cents = (amount: string | null): number | null => {
  const match = amount === null ? null : /^(\d+)(?:\.(\d{1,2}))?$/.exec(amount);
  return match ? Number(match[1]) * 100 + Number((match[2] ?? "").padEnd(2, "0")) : null;
};

const decimal = (value: number): string =>
  `${Math.floor(value / 100)}.${String(value % 100).padStart(2, "0")}`;

type Running = { journeys: number; priced: number; cents: number; people: Set<string> };

const running = (): Running => ({ journeys: 0, priced: 0, cents: 0, people: new Set() });

function count(sum: Running, flight: Flight): void {
  sum.journeys += 1;
  const price = cents(shownPrice(flight).amountAed);
  if (price !== null) {
    sum.priced += 1;
    sum.cents += price;
  }
  for (const person of flight.people) sum.people.add(person);
}

const spend = (sum: Running): Spend => ({
  journeys: sum.journeys,
  priced: sum.priced,
  spendAed: decimal(sum.cents),
  people: [...sum.people].sort((a, b) => a.localeCompare(b)),
});

type Placed = Place & { lat: number; lon: number };
const isPlaced = (place: Place | null): place is Placed =>
  place !== null && place.lat !== null && place.lon !== null;

const placeKey = (place: Placed): string =>
  `${place.code ?? ""}|${place.label ?? ""}|${place.country ?? ""}`;

/** What the map draws for these journeys. */
export function mapData(flights: readonly Flight[]): MapData {
  const places = new Map<string, MapPlace>();
  const routes = new Map<
    string,
    { mode: MapRoute["mode"]; a: MapPlace; b: MapPlace; sum: Running }
  >();
  const cities = new Map<string, { place: Placed; sum: Running }>();
  const countries = new Set<string>();
  let unplaced = 0;

  const touch = (place: Placed): MapPlace => {
    const key = placeKey(place);
    const found = places.get(key) ?? {
      key,
      label: place.label ?? place.code ?? "",
      code: place.code,
      country: place.country,
      lat: place.lat,
      lon: place.lon,
      journeys: 0,
      ...project(place.lat, place.lon),
    };
    found.journeys += 1;
    places.set(key, found);
    return found;
  };

  for (const flight of flights) {
    for (const place of [flight.from, flight.to, flight.cityPlace]) {
      if (place?.country) countries.add(place.country);
    }
    if (flight.mode === "cab") {
      if (!isPlaced(flight.cityPlace)) {
        unplaced += 1;
        continue;
      }
      const key = placeKey(flight.cityPlace);
      const city = cities.get(key) ?? { place: flight.cityPlace, sum: running() };
      count(city.sum, flight);
      cities.set(key, city);
      continue;
    }
    const from = isPlaced(flight.from) ? touch(flight.from) : null;
    const to = isPlaced(flight.to) ? touch(flight.to) : null;
    if (from === null || to === null) {
      unplaced += 1;
      continue;
    }
    if (from.key === to.key) continue; // there and back in one row: a place, no line
    const [a, b] = from.key < to.key ? [from, to] : [to, from];
    const key = `${flight.mode}|${a.key}>${b.key}`;
    const route = routes.get(key) ?? { mode: flight.mode, a, b, sum: running() };
    count(route.sum, flight);
    routes.set(key, route);
  }

  const drawnPlaces = [...places.values()].sort((x, y) => y.journeys - x.journeys);
  const drawnCities = [...cities.entries()].map(([key, { place, sum }]) => ({
    key,
    label: place.label ?? "",
    country: place.country,
    lat: place.lat,
    lon: place.lon,
    ...project(place.lat, place.lon),
    ...spend(sum),
  }));
  return {
    // The most travelled last, so they are drawn on top.
    routes: [...routes.entries()]
      .map(([key, { mode, a, b, sum }]) => ({ key, mode, a, b, ...spend(sum) }))
      .sort((x, y) => x.journeys - y.journeys),
    places: drawnPlaces,
    cities: drawnCities.sort((x, y) => y.journeys - x.journeys),
    countries: [...countries].sort(),
    unplaced,
    points: [...drawnPlaces, ...drawnCities].map(({ x, y }) => ({ x, y })),
  };
}

// --- Lines ---

/** How far a route's line bows away from the straight one, as a share of its length. */
export const BOW: Record<MapRoute["mode"], number> = { flight: 0.2, train: 0.1, bus: 0.04 };

const round = (value: number): number => Math.round(value * 100) / 100;

/** A curve from `a` to `b` that bows towards the top of the map by `bow` of its length. */
export function arcPath(a: Point, b: Point, bow: number): string {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  // The normal that points up (or left, for a line straight up).
  let nx = dy;
  let ny = -dx;
  if (ny > 0 || (ny === 0 && nx > 0)) {
    nx = -nx;
    ny = -ny;
  }
  const cx = (a.x + b.x) / 2 + nx * bow;
  const cy = (a.y + b.y) / 2 + ny * bow;
  return `M${round(a.x)},${round(a.y)}Q${round(cx)},${round(cy)} ${round(b.x)},${round(b.y)}`;
}

/**
 * The line or lines of a route. One that is shorter across the date line (Tokyo to Los Angeles)
 * leaves by one edge of the map and comes back by the other: two lines.
 */
export function routePaths(route: Pick<MapRoute, "a" | "b" | "mode">): string[] {
  const bow = BOW[route.mode];
  const { a, b } = route;
  if (Math.abs(a.lon - b.lon) <= 180) return [arcPath(a, b, bow)];
  const [west, east] = a.x < b.x ? [a, b] : [b, a];
  return [
    arcPath({ x: east.x - WORLD.width, y: east.y }, west, bow),
    arcPath(east, { x: west.x + WORLD.width, y: west.y }, bow),
  ];
}

/** A line's width on screen: thicker the more often travelled. */
export function routeWidth(journeys: number): number {
  return Math.min(2 + (Math.max(journeys, 1) - 1) * 0.75, 6);
}

/** A cab bubble's radius on screen: its area grows with the rides. */
export function cityRadius(rides: number): number {
  return Math.min(6 + 2.5 * Math.sqrt(Math.max(rides, 1)), 22);
}

// --- The view ---

export type Size = { width: number; height: number };
/** screen = k × world + (x, y). */
export type View = { k: number; x: number; y: number };

/** How far in the map zooms, as a multiple of the whole world. */
export const MAX_ZOOM = 64;
const FIT_ZOOM = 24; // fitting never zooms in further than this
const ONE_PLACE_ZOOM = 6;

/**
 * The zoom at which the whole world is as wide as the frame: the furthest out the map goes, so
 * every journey can always be in view. A frame taller than the world at that zoom (a phone) has
 * sea above and below it.
 */
export function minScale(size: Size): number {
  return size.width / WORLD.width;
}

/** The view kept inside the world and inside the zoom limits. */
export function clampView(view: View, size: Size): View {
  const least = minScale(size);
  const k = Math.min(Math.max(view.k, least), least * MAX_ZOOM);
  // A world smaller than the frame sits in its middle; a larger one never shows its edge.
  const within = (offset: number, frame: number, world: number) =>
    world * k <= frame ? (frame - world * k) / 2 : Math.min(0, Math.max(frame - world * k, offset));
  return {
    k,
    x: within(view.x, size.width, WORLD.width),
    y: within(view.y, size.height, WORLD.height),
  };
}

const centred = (k: number, centre: Point, size: Size): View => ({
  k,
  x: size.width / 2 - centre.x * k,
  y: size.height / 2 - centre.y * k,
});

/** Room kept clear around what is fitted, in screen pixels. */
export type Padding = { top: number; right: number; bottom: number; left: number };

/**
 * The room to keep around the journeys in a frame: for the names to the right of the dots, the
 * zoom buttons, and on a narrow frame the card along the bottom.
 */
export function framePadding(size: Size): Padding {
  return size.width < 640
    ? { top: 40, right: 84, bottom: 150, left: 32 }
    : { top: 48, right: 104, bottom: 48, left: 48 };
}

/**
 * The view that shows every point with `padding` around them: the whole world for none, a region
 * around a single one.
 */
export function fitView(
  points: readonly Point[],
  size: Size,
  padding: number | Padding = 56,
): View {
  const least = minScale(size);
  if (points.length === 0) {
    return clampView(centred(least, { x: WORLD.width / 2, y: WORLD.height / 2 }, size), size);
  }
  const pad =
    typeof padding === "number"
      ? { top: padding, right: padding, bottom: padding, left: padding }
      : padding;
  const xs = points.map((p) => p.x);
  const ys = points.map((p) => p.y);
  const [left, right] = [Math.min(...xs), Math.max(...xs)];
  const [top, bottom] = [Math.min(...ys), Math.max(...ys)];
  const room = {
    width: Math.max(size.width - pad.left - pad.right, 1),
    height: Math.max(size.height - pad.top - pad.bottom, 1),
  };
  const spread = Math.max(right - left, bottom - top);
  const k =
    spread < 1e-6
      ? least * ONE_PLACE_ZOOM
      : Math.min(
          room.width / Math.max(right - left, 1e-6),
          room.height / Math.max(bottom - top, 1e-6),
          least * FIT_ZOOM,
        );
  // The middle of the points sits in the middle of the room the padding leaves.
  return clampView(
    {
      k,
      x: pad.left + room.width / 2 - ((left + right) / 2) * k,
      y: pad.top + room.height / 2 - ((top + bottom) / 2) * k,
    },
    size,
  );
}

/** Zoom by `factor`, keeping the screen point `at` where it is. */
export function zoomAt(view: View, factor: number, at: Point, size: Size): View {
  const least = minScale(size);
  const k = Math.min(Math.max(view.k * factor, least), least * MAX_ZOOM);
  const scale = k / view.k;
  return clampView(
    { k, x: at.x - (at.x - view.x) * scale, y: at.y - (at.y - view.y) * scale },
    size,
  );
}

/** The view `t` (0 to 1) of the way from one to another: the centre moves, the zoom eases. */
export function viewBetween(from: View, to: View, t: number, size: Size): View {
  if (t <= 0) return from;
  if (t >= 1) return to;
  const eased = t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
  const centreOf = (view: View): Point => ({
    x: (size.width / 2 - view.x) / view.k,
    y: (size.height / 2 - view.y) / view.k,
  });
  const [a, b] = [centreOf(from), centreOf(to)];
  const k = Math.exp(Math.log(from.k) + (Math.log(to.k) - Math.log(from.k)) * eased);
  return centred(k, { x: a.x + (b.x - a.x) * eased, y: a.y + (b.y - a.y) * eased }, size);
}

/** Where a world point is on screen. */
export function onScreen(point: Point, view: View): Point {
  return { x: point.x * view.k + view.x, y: point.y * view.k + view.y };
}

// --- Names on the map ---

const LABEL_HEIGHT = 14;
const LABEL_GAP = 7; // from the dot to its name
const CHARACTER = 6.4; // about one letter of the 11px label

/**
 * The places to name at this view: the most travelled first, each only where its name is in the
 * frame and doesn't run over one already placed. The rest are named on hover.
 */
export function labelledPlaces(
  places: readonly MapPlace[],
  view: View,
  size: Size,
  most = 16,
): Set<string> {
  const taken: { left: number; top: number; right: number; bottom: number }[] = [];
  const named = new Set<string>();
  for (const place of [...places].sort((a, b) => b.journeys - a.journeys)) {
    if (named.size >= most) break;
    const at = onScreen(place, view);
    const box = {
      left: at.x - LABEL_GAP,
      top: at.y - LABEL_HEIGHT / 2 - 2,
      right: at.x + LABEL_GAP + place.label.length * CHARACTER,
      bottom: at.y + LABEL_HEIGHT / 2 + 2,
    };
    if (box.left < 0 || box.top < 0 || box.right > size.width || box.bottom > size.height) continue;
    const clash = taken.some(
      (t) => box.left < t.right && box.right > t.left && box.top < t.bottom && box.bottom > t.top,
    );
    if (clash) continue;
    taken.push(box);
    named.add(place.key);
  }
  return named;
}
