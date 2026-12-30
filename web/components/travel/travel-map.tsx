"use client";

import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
  type MouseEvent,
  type PointerEvent,
} from "react";
import { geoPath } from "d3-geo";
import { Maximize2, Minus, Plus, type LucideIcon } from "lucide-react";
import { feature } from "topojson-client";
import type { GeometryCollection, Topology } from "topojson-specification";
import world from "world-atlas/countries-50m.json";

import countryIds from "@/lib/country-ids.json";
import { formatMoney } from "@/lib/invoices";
import { countryLabel } from "@/lib/overview";
import {
  journeyCountLabel,
  modeCountLabel,
  modeLabel,
  spendNote,
  type Flight,
  type Mode,
} from "@/lib/travel";
import {
  cityRadius,
  clampView,
  fitView,
  framePadding,
  labelledPlaces,
  mapData,
  onScreen,
  routePaths,
  routeWidth,
  viewBetween,
  worldProjection,
  zoomAt,
  type MapCity,
  type MapPlace,
  type MapRoute,
  type Point,
  type Size,
  type View,
} from "@/lib/travel-map";

// Colours: the land and sea are neutral, so the only hues are the three kinds of line (blue,
// orange, aqua: told apart by colour-blind readers too, and by their dashes). Cab rides are
// bubbles in the text colour. Each has its own step for the dark theme.
const COLOURS = [
  "[--sea:#f5f5f5] [--land:#e9e9e9] [--visited:#cdcdcd] [--coast:#ffffff]",
  "[--flight:#257de0] [--train:#f47230] [--bus:#00b894]",
  "dark:[--sea:#171717] dark:[--land:#262626] dark:[--visited:#474747] dark:[--coast:#171717]",
  "dark:[--flight:#338ced] dark:[--train:#e76624] dark:[--bus:#00a888]",
].join(" ");

const DASHES: Record<MapRoute["mode"], string | undefined> = {
  flight: undefined,
  train: "7 4",
  bus: "1 5",
};
const MOVE_MS = 700;
const DRAG_FROM = 4; // pixels a pointer moves before it is a drag, not a click

type Outline = { id: string; code: string | null; d: string };
let outlines: Outline[] | null = null;

/** Every country's outline in world units, worked out once. */
function land(): Outline[] {
  if (outlines) return outlines;
  const topology = world as unknown as Topology<{ countries: GeometryCollection }>;
  const codes = countryIds as Record<string, string>;
  const path = geoPath(worldProjection()).digits(1);
  const found: Outline[] = [];
  feature(topology, topology.objects.countries).features.forEach((country, n) => {
    const d = path(country);
    if (d)
      found.push({
        id: `${country.id ?? "none"}-${n}`,
        code: codes[String(country.id)] ?? null,
        d,
      });
  });
  outlines = found;
  return found;
}

/** The land, with the countries visited a shade darker. `visited`: their codes, joined. */
const Land = memo(function Land({ visited }: { visited: string }) {
  const codes = new Set(visited.split(","));
  return (
    <g aria-hidden>
      {land().map((country) => {
        const been = country.code !== null && codes.has(country.code);
        return (
          <path
            key={country.id}
            d={country.d}
            fill={been ? "var(--visited)" : "var(--land)"}
            stroke="var(--coast)"
            strokeWidth={0.6}
            strokeLinejoin="round"
            vectorEffect="non-scaling-stroke"
            data-visited={been ? country.code : undefined}
            className="transition-[fill] duration-500"
          />
        );
      })}
    </g>
  );
});

type Target = { kind: "route" | "place" | "city"; key: string };
const same = (a: Target | null, b: Target): boolean => a?.kind === b.kind && a.key === b.key;

const placeTitle = (place: Pick<MapPlace, "label" | "code">): string =>
  place.code && place.code !== place.label ? `${place.label} ${place.code}` : place.label;

/**
 * The Travel map (S-34.37): the journeys the filters leave, on a world map drawn in the app.
 * A line for each route (thicker the more often travelled; solid for flights, dashed for trains,
 * dotted for buses), a dot for each place, a bubble for each city's cab rides, and the countries
 * visited a shade darker. The view fits whatever is drawn and moves there when the filters
 * change; drag to move, pinch or Ctrl + scroll or the buttons to zoom. Hover, focus or tap a
 * line, a dot or a bubble for its journeys, travellers and spend. Nothing is fetched: the
 * outlines are bundled (Natural Earth).
 */
export default function TravelMap({ flights, person }: { flights: Flight[]; person: string }) {
  const data = useMemo(() => mapData(flights), [flights]);
  const lines = useMemo(
    () => data.routes.map((route) => ({ route, paths: routePaths(route) })),
    [data.routes],
  );
  const surface = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<Size | null>(null);
  const [view, setViewState] = useState<View | null>(null);
  const [hover, setHover] = useState<Target | null>(null);
  const [picked, setPicked] = useState<Target | null>(null);
  const current = useRef<{ view: View | null; size: Size | null }>({ view: null, size: null });
  const animation = useRef<number | null>(null);
  const pointers = useRef(new Map<number, { start: Point; last: Point }>());
  const moved = useRef(false);

  const setView = useCallback((next: View) => {
    current.current.view = next;
    setViewState(next);
  }, []);

  const stop = useCallback(() => {
    if (animation.current !== null) cancelAnimationFrame(animation.current);
    animation.current = null;
  }, []);

  /** Move the view to `target`, smoothly unless there is no view yet or motion is reduced. */
  const moveTo = useCallback(
    (target: View, within: Size, duration = MOVE_MS) => {
      stop();
      const from = current.current.view;
      const still = from === null || window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const started = performance.now();
      const step = (now: number) => {
        const t = still ? 1 : Math.min((now - started) / duration, 1);
        setView(clampView(viewBetween(from ?? target, target, t, within), within));
        animation.current = t < 1 ? requestAnimationFrame(step) : null;
      };
      animation.current = requestAnimationFrame(step);
    },
    [setView, stop],
  );

  useEffect(() => {
    const element = surface.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      if (width <= 0 || height <= 0) return;
      current.current.size = { width, height };
      setSize({ width, height });
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  // Fit whatever is drawn: when the journeys change (a filter), and when the frame does.
  useEffect(() => {
    if (size) moveTo(fitView(data.points, size, framePadding(size)), size);
    return stop;
  }, [data.points, size, moveTo, stop]);

  // Ctrl or ⌘ + scroll zooms (a trackpad pinch arrives as one); a plain scroll moves the page.
  useEffect(() => {
    const element = surface.current;
    if (!element) return;
    const onWheel = (event: WheelEvent) => {
      const { view: now, size: within } = current.current;
      if (!(event.ctrlKey || event.metaKey) || !now || !within) return;
      event.preventDefault();
      stop();
      const box = element.getBoundingClientRect();
      const at = { x: event.clientX - box.left, y: event.clientY - box.top };
      setView(zoomAt(now, Math.exp(-event.deltaY * 0.01), at, within));
    };
    element.addEventListener("wheel", onWheel, { passive: false });
    return () => element.removeEventListener("wheel", onWheel);
  }, [setView, stop]);

  const local = (event: { clientX: number; clientY: number }): Point => {
    const box = surface.current?.getBoundingClientRect();
    return { x: event.clientX - (box?.left ?? 0), y: event.clientY - (box?.top ?? 0) };
  };

  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    const at = local(event);
    if (pointers.current.size === 0) moved.current = false;
    pointers.current.set(event.pointerId, { start: at, last: at });
    stop();
  };

  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const pointer = pointers.current.get(event.pointerId);
    const { view: now, size: within } = current.current;
    if (!pointer || !now || !within) return;
    const at = local(event);
    const others = [...pointers.current.entries()].filter(([id]) => id !== event.pointerId);
    if (others.length === 0) {
      const far = Math.hypot(at.x - pointer.start.x, at.y - pointer.start.y) >= DRAG_FROM;
      if (!moved.current && !far) return;
      if (!moved.current) event.currentTarget.setPointerCapture(event.pointerId);
      moved.current = true;
      setView(
        clampView(
          { k: now.k, x: now.x + at.x - pointer.last.x, y: now.y + at.y - pointer.last.y },
          within,
        ),
      );
    } else {
      // Two fingers: zoom by how far apart they moved, around the point between them.
      const other = others[0][1].last;
      const between = (a: Point, b: Point): Point => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });
      const apart = (a: Point, b: Point): number => Math.hypot(a.x - b.x, a.y - b.y);
      const [was, is] = [between(pointer.last, other), between(at, other)];
      const zoomed = zoomAt(
        now,
        apart(at, other) / Math.max(apart(pointer.last, other), 1),
        is,
        within,
      );
      moved.current = true;
      setView(
        clampView({ ...zoomed, x: zoomed.x + is.x - was.x, y: zoomed.y + is.y - was.y }, within),
      );
    }
    pointer.last = at;
  };

  const onPointerEnd = (event: PointerEvent<HTMLDivElement>) => {
    pointers.current.delete(event.pointerId);
  };

  const zoom = (factor: number, at?: Point) => {
    const { view: now, size: within } = current.current;
    if (!now || !within) return;
    const centre = at ?? { x: within.width / 2, y: within.height / 2 };
    moveTo(zoomAt(now, factor, centre, within), within, 250);
  };

  /** What a line, dot or bubble needs to be hovered, focused, tapped or picked by keyboard. */
  const mark = (target: Target, label: string) => ({
    role: "button",
    tabIndex: 0,
    "aria-label": label,
    "aria-pressed": same(picked, target),
    style: { cursor: "pointer", outline: "none" } satisfies CSSProperties,
    onPointerEnter: (event: PointerEvent) => {
      if (event.pointerType === "mouse") setHover(target);
    },
    onPointerLeave: () => setHover(null),
    onFocus: () => setHover(target),
    onBlur: () => setHover(null),
    onClick: (event: MouseEvent) => {
      event.stopPropagation();
      if (!moved.current) setPicked(same(picked, target) ? null : target);
    },
    onKeyDown: (event: KeyboardEvent) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      setPicked(same(picked, target) ? null : target);
    },
  });

  // What the card shows: the mark under the pointer, else the one tapped, if it is still drawn.
  const active = hover ?? picked;
  const route = active?.kind === "route" ? data.routes.find((r) => r.key === active.key) : null;
  const place = active?.kind === "place" ? data.places.find((p) => p.key === active.key) : null;
  const city = active?.kind === "city" ? data.cities.find((c) => c.key === active.key) : null;
  const lit = route ?? place ?? city ?? null;
  // The places at the ends of the active route stand out with it.
  const ends = route ? new Set([route.a.key, route.b.key]) : null;

  const named = useMemo(
    () => (view && size ? labelledPlaces(data.places, view, size) : new Set<string>()),
    [data.places, view, size],
  );
  const modes = (["flight", "train", "bus"] as const).filter((mode) =>
    data.routes.some((r) => r.mode === mode),
  );
  const summary = `Map: ${data.routes.length} ${data.routes.length === 1 ? "route" : "routes"}, ${
    data.places.length
  } ${data.places.length === 1 ? "place" : "places"}, ${data.cities.length} ${
    data.cities.length === 1 ? "city" : "cities"
  } with cab rides`;

  return (
    <section
      className={`flex flex-col gap-2 ${COLOURS}`}
      aria-label="Map of journeys"
      data-testid="travel-map"
      data-routes={data.routes.length}
    >
      <div className="relative overflow-hidden rounded-xl border bg-(--sea)">
        <div
          ref={surface}
          className="h-[26rem] touch-none select-none sm:h-[34rem]"
          style={{ cursor: "grab" }}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerEnd}
          onPointerCancel={onPointerEnd}
          onClick={() => {
            if (!moved.current) setPicked(null);
          }}
          onDoubleClick={(event) => zoom(2, local(event))}
        >
          {view && size && (
            <svg width={size.width} height={size.height} role="group" aria-label={summary}>
              <g transform={`translate(${view.x},${view.y}) scale(${view.k})`}>
                <Land visited={data.countries.join(",")} />
                {lines.map(({ route: line, paths }) => {
                  const on = route?.key === line.key;
                  const target: Target = { kind: "route", key: line.key };
                  return (
                    <g
                      key={line.key}
                      data-testid="map-route"
                      data-mode={line.mode}
                      data-journeys={line.journeys}
                      {...mark(
                        target,
                        `${placeTitle(line.a)} to ${placeTitle(line.b)}: ${modeCountLabel(line.mode, line.journeys)}`,
                      )}
                    >
                      {paths.map((d) => (
                        <path
                          key={d}
                          d={d}
                          fill="none"
                          stroke={`var(--${line.mode})`}
                          strokeWidth={routeWidth(line.journeys) + (on ? 1.5 : 0)}
                          strokeDasharray={DASHES[line.mode]}
                          strokeLinecap="round"
                          vectorEffect="non-scaling-stroke"
                          opacity={lit && !on ? 0.25 : 0.9}
                          className="transition-opacity duration-150"
                        />
                      ))}
                      {/* A wider line nobody sees, so the route is easy to point at. */}
                      {paths.map((d) => (
                        <path
                          key={`hit-${d}`}
                          d={d}
                          fill="none"
                          stroke="transparent"
                          strokeWidth={18}
                          vectorEffect="non-scaling-stroke"
                          pointerEvents="stroke"
                        />
                      ))}
                    </g>
                  );
                })}
              </g>

              {data.cities.map((bubble) => {
                const at = onScreen(bubble, view);
                const radius = cityRadius(bubble.journeys);
                const on = city?.key === bubble.key;
                // Its number of rides shows unless a place's dot sits on top of it.
                const covered = data.places.some((dot) => {
                  const there = onScreen(dot, view);
                  return Math.hypot(there.x - at.x, there.y - at.y) < radius;
                });
                return (
                  <g
                    key={bubble.key}
                    transform={`translate(${at.x},${at.y})`}
                    data-testid="map-city"
                    opacity={lit && !on ? 0.35 : 1}
                    className="text-foreground transition-opacity duration-150"
                    {...mark(
                      { kind: "city", key: bubble.key },
                      `${bubble.label}: ${modeCountLabel("cab", bubble.journeys)}`,
                    )}
                  >
                    <circle r={Math.max(radius, 12)} fill="transparent" />
                    <circle
                      r={radius}
                      fill="currentColor"
                      fillOpacity={on ? 0.3 : 0.16}
                      stroke="currentColor"
                      strokeOpacity={0.7}
                      strokeWidth={on ? 2 : 1.25}
                    />
                    {radius >= 9 && !covered && (
                      <text
                        textAnchor="middle"
                        dominantBaseline="central"
                        fontSize={10}
                        fontWeight={600}
                        fill="currentColor"
                        className="tabular-nums"
                        aria-hidden
                      >
                        {bubble.journeys}
                      </text>
                    )}
                  </g>
                );
              })}

              {data.places.map((dot) => {
                const at = onScreen(dot, view);
                const on = place?.key === dot.key || (ends?.has(dot.key) ?? false);
                return (
                  <g
                    key={dot.key}
                    transform={`translate(${at.x},${at.y})`}
                    data-testid="map-place"
                    opacity={lit && !on ? 0.35 : 1}
                    className="text-foreground transition-opacity duration-150"
                    {...mark(
                      { kind: "place", key: dot.key },
                      `${placeTitle(dot)}: ${journeyCountLabel(dot.journeys)}`,
                    )}
                  >
                    <circle r={12} fill="transparent" />
                    <circle
                      r={on ? 5 : 4}
                      fill="var(--sea)"
                      stroke="currentColor"
                      strokeWidth={on ? 2.25 : 1.75}
                    />
                    {(on || named.has(dot.key)) && (
                      <text
                        x={8}
                        dominantBaseline="central"
                        fontSize={11}
                        fontWeight={on ? 600 : 500}
                        fill="currentColor"
                        stroke="var(--sea)"
                        strokeWidth={3}
                        strokeLinejoin="round"
                        paintOrder="stroke"
                        aria-hidden
                      >
                        {dot.label}
                      </text>
                    )}
                  </g>
                );
              })}
            </svg>
          )}
        </div>

        {view && size && data.points.length === 0 && (
          <p className="pointer-events-none absolute inset-x-0 top-1/2 mx-auto w-fit -translate-y-1/2 rounded-full border bg-card/90 px-3 py-1.5 text-sm text-muted-foreground">
            No places to show for these filters.
          </p>
        )}

        <div className="absolute top-3 right-3 flex flex-col overflow-hidden rounded-lg border bg-card shadow-sm">
          <ZoomButton label="Zoom in" icon={Plus} onClick={() => zoom(2)} />
          <ZoomButton label="Zoom out" icon={Minus} onClick={() => zoom(0.5)} />
          <ZoomButton
            label="Fit the journeys"
            icon={Maximize2}
            onClick={() => size && moveTo(fitView(data.points, size, framePadding(size)), size)}
          />
        </div>

        {lit && (
          <div
            className="pointer-events-none absolute inset-x-3 bottom-3 flex flex-col gap-1 rounded-lg border bg-card/95 p-3 text-sm shadow-md sm:right-auto sm:max-w-xs sm:min-w-56"
            role="status"
            data-testid="map-card"
          >
            {route && <RouteCard route={route} person={person} />}
            {city && <CityCard city={city} person={person} />}
            {place && <PlaceCard place={place} />}
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
        {modes.map((mode) => (
          <span key={mode} className="flex items-center gap-1.5">
            <ModeKey mode={mode} />
            {modeLabel(mode)}
          </span>
        ))}
        {data.cities.length > 0 && (
          <span className="flex items-center gap-1.5">
            <span
              className="size-3 rounded-full border border-foreground/70 bg-foreground/15"
              aria-hidden
            />
            Cab rides, by city
          </span>
        )}
        {data.countries.length > 0 && (
          <span className="flex items-center gap-1.5">
            <span className="size-3 rounded-[3px] bg-(--visited)" aria-hidden />
            Countries visited
          </span>
        )}
        {data.unplaced > 0 && (
          <span data-testid="map-unplaced">
            {journeyCountLabel(data.unplaced)} not on the map: the place isn&rsquo;t known
          </span>
        )}
        <span className="ml-auto hidden sm:inline">
          Drag to move. Pinch, or Ctrl + scroll, to zoom.
        </span>
      </div>
    </section>
  );
}

function ZoomButton({
  label,
  icon: Icon,
  onClick,
}: {
  label: string;
  icon: LucideIcon;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      onClick={onClick}
      className="flex size-8 items-center justify-center border-b text-muted-foreground last:border-b-0 hover:bg-muted hover:text-foreground"
    >
      <Icon className="size-4" aria-hidden />
    </button>
  );
}

/** A short stroke in a mode's colour and dashes: the key to its lines. */
function ModeKey({ mode }: { mode: MapRoute["mode"] }) {
  return (
    <svg width={22} height={8} aria-hidden>
      <line
        x1={2}
        x2={20}
        y1={4}
        y2={4}
        stroke={`var(--${mode})`}
        strokeWidth={2.5}
        strokeDasharray={DASHES[mode]}
        strokeLinecap="round"
      />
    </svg>
  );
}

/** The spend of a route or a city's rides: the amount first, then whose share and what it covers. */
function SpendLine({
  spend,
  person,
}: {
  spend: Pick<MapRoute, "journeys" | "priced" | "spendAed">;
  person: string;
}) {
  if (spend.priced === 0) return <p className="text-muted-foreground">No price known</p>;
  const note = spendNote({ flights: spend.journeys, priced: spend.priced }, person);
  return (
    <p>
      <span className="font-semibold tabular-nums">{formatMoney(spend.spendAed, "AED")}</span>
      {note && <span className="text-xs text-muted-foreground"> · {note}</span>}
    </p>
  );
}

function People({ people }: { people: string[] }) {
  return (
    <p className="text-xs text-muted-foreground">
      {people.length > 0 ? people.join(", ") : "Travellers not known"}
    </p>
  );
}

function RouteCard({ route, person }: { route: MapRoute; person: string }) {
  return (
    <>
      <p className="font-medium">
        {placeTitle(route.a)} ↔ {placeTitle(route.b)}
      </p>
      <p className="flex items-center gap-1.5">
        <ModeKey mode={route.mode} />
        {modeCountLabel(route.mode as Mode, route.journeys)}
      </p>
      <SpendLine spend={route} person={person} />
      <People people={route.people} />
    </>
  );
}

function CityCard({ city, person }: { city: MapCity; person: string }) {
  return (
    <>
      <p className="font-medium">
        {city.label}
        {city.country && (
          <span className="font-normal text-muted-foreground"> · {countryLabel(city.country)}</span>
        )}
      </p>
      <p>{modeCountLabel("cab", city.journeys)}</p>
      <SpendLine spend={city} person={person} />
      <People people={city.people} />
    </>
  );
}

function PlaceCard({ place }: { place: MapPlace }) {
  return (
    <>
      <p className="font-medium">
        {placeTitle(place)}
        {place.country && (
          <span className="font-normal text-muted-foreground">
            {" "}
            · {countryLabel(place.country)}
          </span>
        )}
      </p>
      <p>{journeyCountLabel(place.journeys)}</p>
    </>
  );
}
