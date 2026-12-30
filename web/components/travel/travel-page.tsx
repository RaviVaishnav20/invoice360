"use client";

import {
  Fragment,
  useCallback,
  useEffect,
  useState,
  type ComponentProps,
  type FormEvent,
} from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  Bus,
  CarTaxiFront,
  ChevronDown,
  ChevronRight,
  FileText,
  List,
  Loader2,
  Map as MapIcon,
  Plane,
  Plus,
  TrainFront,
  type LucideIcon,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { SortableHeader } from "@/components/ui/sortable-header";
import { callApi } from "@/lib/api";
import { formatInvoiceDate } from "@/lib/invoices";
import { countryLabel } from "@/lib/overview";
import { sortRows, type SortColumn, type SortState } from "@/lib/sort";
import {
  airlineLine,
  byModeLabel,
  byYear,
  cabPlace,
  documentHref,
  documentKindLabel,
  EMPTY_FORM,
  flightBody,
  flightForm,
  FLIGHTS_PATH,
  formatDistance,
  isPartShare,
  journeyCountLabel,
  journeysLabel,
  modeLabel,
  modeName,
  MODES,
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
  type FlightForm,
  type Mode,
  type Travel,
  type TravelFilters,
  type TravelView,
} from "@/lib/travel";
import { useUrlSort } from "@/lib/use-url-sort";

const SORT_KEYS = ["date", "route", "airline", "travellers", "price"] as const;
type SortKey = (typeof SORT_KEYS)[number];

const COLUMNS: Record<SortKey, SortColumn<Flight>> = {
  date: { kind: "date", value: (f) => `${f.date}T${f.time ?? "00:00"}` },
  route: { kind: "text", value: (f) => routeLabel(f) },
  airline: { kind: "text", value: (f) => airlineLine(f) },
  travellers: { kind: "text", value: (f) => f.people.join(", ") },
  price: { kind: "number", value: (f) => shownPrice(f).amountAed ?? null },
};

// The map and its outlines load only when the Map view is opened.
const MAP_FRAME = "h-[26rem] rounded-xl border sm:h-[34rem]";
const TravelMap = dynamic(() => import("@/components/travel/travel-map"), {
  ssr: false,
  loading: () => <div aria-busy="true" className={`${MAP_FRAME} animate-pulse bg-muted`} />,
});

const MODE_ICONS: Record<Mode, LucideIcon> = {
  flight: Plane,
  train: TrainFront,
  bus: Bus,
  cab: CarTaxiFront,
};

/**
 * Travel (S-34.20): every flight the user has taken, from flight tickets, boarding passes,
 * itineraries and airline emails, or added by hand; and (S-34.35) every train, bus and cab
 * journey from its ticket or receipt, each with its mode's icon. Totals and a count by year sit
 * on top; the list is grouped by year, and each journey opens to show its documents, and to edit
 * or remove it. The totals include the spend (S-34.36) with each traveller's share under them;
 * with a traveller picked, the spend and every price are that person's share. A List / Map
 * toggle (S-34.37), kept in the URL, swaps the list for a map of the same filtered journeys.
 * Never shown during "view as".
 */
export function TravelPage() {
  const [filters, setFilters] = useState<TravelFilters>(NO_FILTERS);
  const [travel, setTravel] = useState<Travel | null>(null);
  // The traveller the journeys on screen were asked for: it changes with them, not before, so a
  // spend is never labelled as a share it isn't yet.
  const [person, setPerson] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loads, setLoads] = useState(0);
  const [adding, setAdding] = useState(false);
  const reload = useCallback(() => setLoads((n) => n + 1), []);
  const [sort, sortBy] = useUrlSort(SORT_KEYS);
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const view = travelView(new URLSearchParams(searchParams.toString()));
  const showView = (next: TravelView) => {
    const query = withTravelView(new URLSearchParams(searchParams.toString()), next);
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  };

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", travelPath(filters)).then((result) => {
      if (!live) return;
      if (!result.ok) return setError(result.message);
      setError(null);
      setTravel(parseTravel(result.data));
      setPerson(filters.person);
    });
    return () => {
      live = false;
    };
  }, [filters, loads]);

  const filtered = Object.values(filters).some(Boolean);
  const hasAny = travel !== null && (travel.options.years.length > 0 || filtered);

  return (
    <div className="flex max-w-5xl flex-col gap-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <h1 className="text-xl font-semibold">Travel</h1>
          <p className="text-sm text-muted-foreground">
            Every flight, train, bus and cab ride from your tickets, receipts and emails.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {hasAny && <ViewToggle view={view} onChange={showView} />}
          {!adding && (
            <Button type="button" variant="outline" onClick={() => setAdding(true)}>
              <Plus aria-hidden />
              Add journey
            </Button>
          )}
        </div>
      </div>

      {adding && (
        <FlightEditor
          title="Add a journey"
          initial={EMPTY_FORM}
          onCancel={() => setAdding(false)}
          onSave={async (form) => {
            const body = flightBody(form);
            if (typeof body === "string") return body;
            const result = await callApi<unknown>("POST", FLIGHTS_PATH, body);
            if (!result.ok) return result.message;
            if (!parseFlight(result.data)) return "Something went wrong. Try again.";
            setAdding(false);
            reload();
            return null;
          }}
        />
      )}

      {error ? (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      ) : travel === null ? (
        <div aria-busy="true" className="h-24 animate-pulse rounded-xl bg-muted" />
      ) : !hasAny ? (
        <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed p-10 text-center">
          <Plane className="size-8 text-muted-foreground" aria-hidden />
          <p className="text-sm font-medium">No journeys yet</p>
          <p className="max-w-md text-sm text-muted-foreground">
            Upload an e-ticket, a boarding pass, a train or bus ticket or a cab receipt, or search{" "}
            <Link href="/email" className="underline">
              Email
            </Link>{" "}
            for &ldquo;Airline emails since 2017&rdquo;.
          </p>
        </div>
      ) : (
        <>
          <Filters travel={travel} filters={filters} onChange={setFilters} />
          <Totals travel={travel} person={person} />
          {view === "map" && <TravelMap flights={travel.flights} person={person} />}
          {person === "" && travel.totals.priced > 0 && (
            <ByTraveller
              travel={travel}
              onPerson={(person) => setFilters({ ...filters, person })}
            />
          )}
          <Timeline
            travel={travel}
            year={filters.year}
            onYear={(year) => setFilters({ ...filters, year })}
          />
          {view === "map" ? null : travel.flights.length === 0 ? (
            <p className="text-sm text-muted-foreground">No journeys match these filters.</p>
          ) : (
            byYear(travel.flights).map((group) => {
              const rows = sort ? sortRows(group.flights, COLUMNS, sort) : group.flights;
              return (
                <section
                  key={group.year}
                  className="flex flex-col gap-2"
                  aria-labelledby={`year-${group.year}`}
                  data-testid="travel-year"
                >
                  <h2 id={`year-${group.year}`} className="text-base font-semibold">
                    {group.year}{" "}
                    <span className="text-sm font-normal text-muted-foreground">
                      · {journeysLabel(group.flights.map((f) => f.mode))}
                    </span>
                  </h2>
                  <FlightTable
                    rows={rows}
                    person={person}
                    sort={sort}
                    onSort={sortBy}
                    onChanged={reload}
                  />
                </section>
              );
            })
          )}
        </>
      )}
    </div>
  );
}

/** List or Map: two buttons, the one showing pressed. */
function ViewToggle({
  view,
  onChange,
}: {
  view: TravelView;
  onChange: (view: TravelView) => void;
}) {
  const options: { value: TravelView; label: string; icon: LucideIcon }[] = [
    { value: "list", label: "List", icon: List },
    { value: "map", label: "Map", icon: MapIcon },
  ];
  return (
    <div role="group" aria-label="View" className="flex rounded-lg border p-0.5">
      {options.map(({ value, label, icon: Icon }) => (
        <button
          key={value}
          type="button"
          aria-pressed={view === value}
          onClick={() => onChange(value)}
          className={`flex h-7 items-center gap-1.5 rounded-md px-2.5 text-sm ${
            view === value
              ? "bg-muted font-medium text-foreground"
              : "text-muted-foreground hover:text-foreground"
          }`}
        >
          <Icon className="size-4" aria-hidden />
          {label}
        </button>
      ))}
    </div>
  );
}

function Filters({
  travel,
  filters,
  onChange,
}: {
  travel: Travel;
  filters: TravelFilters;
  onChange: (filters: TravelFilters) => void;
}) {
  const { options } = travel;
  const select = (
    key: keyof TravelFilters,
    label: string,
    all: string,
    values: { value: string; label: string }[],
  ) => (
    <div className="flex min-w-0 flex-col gap-1.5">
      <Label htmlFor={`travel-${key}`}>{label}</Label>
      <NativeSelect
        id={`travel-${key}`}
        value={filters[key]}
        onChange={(e) => onChange({ ...filters, [key]: e.target.value })}
      >
        <option value="">{all}</option>
        {values.map((v) => (
          <option key={v.value} value={v.value}>
            {v.label}
          </option>
        ))}
      </NativeSelect>
    </div>
  );
  // "How" is offered once there is more than flights to choose from.
  const byMode = options.modes.length > 1 || filters.mode !== "";
  return (
    <div
      className={`grid grid-cols-2 gap-3 ${byMode ? "sm:grid-cols-5" : "sm:grid-cols-4"}`}
      aria-label="Filters"
      role="group"
    >
      {byMode &&
        select(
          "mode",
          "How",
          "All travel",
          MODES.filter((m) => options.modes.includes(m)).map((m) => ({
            value: m,
            label: modeLabel(m),
          })),
        )}
      {select(
        "year",
        "Year",
        "All years",
        options.years.map((y) => ({ value: String(y), label: String(y) })),
      )}
      {select(
        "person",
        "Traveller",
        "Everyone",
        options.people.map((p) => ({ value: p, label: p })),
      )}
      {select(
        "airline",
        "Airline",
        "All airlines",
        options.airlines.map((a) => ({ value: a, label: a })),
      )}
      {select(
        "country",
        "Country",
        "All countries",
        options.countries.map((c) => ({ value: c, label: countryLabel(c) })),
      )}
    </div>
  );
}

function Totals({ travel, person }: { travel: Travel; person: string }) {
  const { totals } = travel;
  // Flights only: the page reads as it always did. Other modes: journeys, with each mode's count.
  const onlyFlights = totals.flights === totals.byMode.flight;
  const note = spendNote(totals, person);
  const figures: { label: string; value: string; note?: string }[] = [
    onlyFlights
      ? { label: "Flights", value: totals.flights.toLocaleString("en-GB") }
      : {
          label: "Journeys",
          value: totals.flights.toLocaleString("en-GB"),
          note: byModeLabel(totals.byMode),
        },
    { label: "Countries", value: totals.countries.toLocaleString("en-GB") },
    { label: "Airlines", value: totals.airlines.toLocaleString("en-GB") },
    { label: "Distance", value: formatDistance(totals.distanceKm) },
  ];
  return (
    <dl className="grid grid-cols-2 gap-3 sm:grid-cols-5" data-testid="travel-totals">
      {/* The spend leads: the full width on a phone, the first of five from sm up. */}
      <div
        className="col-span-2 flex min-w-0 flex-col gap-0.5 rounded-xl border bg-muted/30 p-3 sm:col-span-1"
        data-testid="travel-spend"
      >
        <dt className="text-xs text-muted-foreground">Spend</dt>
        <dd className="text-lg font-semibold tabular-nums">
          {totals.priced === 0 ? "—" : spendLabel(totals)}
        </dd>
        {note && <dd className="text-xs text-muted-foreground">{note}</dd>}
      </div>
      {figures.map((f) => (
        <div key={f.label} className="flex min-w-0 flex-col gap-0.5 rounded-xl border p-3">
          <dt className="text-xs text-muted-foreground">{f.label}</dt>
          <dd className="text-lg font-semibold tabular-nums">{f.value}</dd>
          {f.note && (
            <dd className="text-xs text-muted-foreground" data-testid="travel-by-mode">
              {f.note}
            </dd>
          )}
        </div>
      ))}
    </dl>
  );
}

/**
 * Each traveller's journeys and share of the spend, most spend first, as bars. A journey's price
 * is split evenly between its travellers. A click on a name filters the page by that traveller.
 */
function ByTraveller({ travel, onPerson }: { travel: Travel; onPerson: (person: string) => void }) {
  const rows = travel.totals.byPerson;
  return (
    <section
      aria-labelledby="travel-by-person-title"
      className="flex flex-col gap-3 rounded-xl border p-4"
      data-testid="travel-by-person"
    >
      <div className="flex flex-col gap-0.5">
        <h2 id="travel-by-person-title" className="text-sm font-medium">
          By traveller
        </h2>
        <p className="text-xs text-muted-foreground">
          A price is split evenly between the travellers on a journey.
        </p>
      </div>
      <ul className="flex flex-col gap-2.5">
        {rows.map((row) => (
          <li key={row.name ?? ""} className="flex flex-col gap-1" data-testid="travel-person">
            <div className="flex items-baseline justify-between gap-3 text-sm">
              <span className="flex min-w-0 items-baseline gap-1.5">
                {row.name === null ? (
                  <span className="truncate text-muted-foreground">{personLabel(null)}</span>
                ) : (
                  <button
                    type="button"
                    onClick={() => onPerson(row.name ?? "")}
                    aria-label={`Filter by ${row.name}`}
                    className="truncate rounded-sm font-medium underline-offset-4 hover:underline"
                  >
                    {row.name}
                  </button>
                )}
                <span className="shrink-0 text-xs text-muted-foreground">
                  {journeyCountLabel(row.journeys)}
                </span>
              </span>
              <span className="shrink-0 tabular-nums">{spendLabel(row)}</span>
            </div>
            <div className="h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden>
              <div
                className="h-full rounded-full bg-primary/60"
                style={{ width: `${spendPercent(row, rows)}%` }}
              />
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Journeys per year as bars; a click shows that year only, a second click every year. */
function Timeline({
  travel,
  year,
  onYear,
}: {
  travel: Travel;
  year: string;
  onYear: (year: string) => void;
}) {
  const years = [...travel.years].sort((a, b) => a.year - b.year);
  if (years.length < 2) return null;
  const most = Math.max(...years.map((y) => y.flights), 1);
  return (
    <section aria-label="Journeys by year" className="rounded-xl border p-4" data-testid="timeline">
      <div className="flex h-28 items-end gap-2 overflow-x-auto">
        {years.map((y) => {
          const active = year === String(y.year);
          return (
            <button
              key={y.year}
              type="button"
              onClick={() => onYear(active ? "" : String(y.year))}
              aria-pressed={active}
              aria-label={`${y.year}: ${y.flights} ${y.flights === 1 ? "journey" : "journeys"}`}
              className="group flex h-full min-w-10 flex-1 flex-col items-center justify-end gap-1"
            >
              <span className="text-xs text-muted-foreground tabular-nums">{y.flights}</span>
              <span
                className={
                  active
                    ? "w-full rounded-t bg-primary"
                    : "w-full rounded-t bg-primary/30 group-hover:bg-primary/50"
                }
                style={{ height: `${Math.max(6, (y.flights / most) * 72)}px` }}
              />
              <span className="text-xs tabular-nums">{y.year}</span>
            </button>
          );
        })}
      </div>
    </section>
  );
}

function FlightTable({
  rows,
  person,
  sort,
  onSort,
  onChanged,
}: {
  rows: Flight[];
  /** The traveller filtered by: prices are then that person's share. */
  person: string;
  sort: SortState<SortKey>;
  onSort: (key: SortKey) => void;
  onChanged: () => void;
}) {
  const [open, setOpen] = useState<string | null>(null);
  const header = (key: SortKey, label: string, numeric = false) => (
    <SortableHeader
      label={label}
      sortKey={key}
      state={sort}
      onSort={onSort}
      numeric={numeric}
      className="px-2 py-1.5 font-normal"
    />
  );
  return (
    <div className="overflow-hidden rounded-xl border">
      {/* Fixed columns from sm up, so every year's table lines up with the others. */}
      <table className="w-full text-sm sm:table-fixed">
        <colgroup className="hidden sm:table-column-group">
          <col className="w-8" />
          <col className="w-32" />
          <col />
          <col className="w-[22%]" />
          <col className="w-[24%]" />
          <col className="w-36" />
        </colgroup>
        <thead className="hidden bg-muted/40 text-left text-xs text-muted-foreground sm:table-header-group">
          <tr>
            <th scope="col" className="w-8" aria-label="Open" />
            {header("date", "Date")}
            {header("route", "Route")}
            {header("airline", "Airline or operator")}
            {header("travellers", "Travellers")}
            {header("price", person ? "Share" : "Price", true)}
          </tr>
        </thead>
        <tbody className="divide-y">
          {rows.map((flight) => {
            const isOpen = open === flight.id;
            const ModeIcon = MODE_ICONS[flight.mode];
            const toggle = () => setOpen(isOpen ? null : flight.id);
            return (
              <Fragment key={flight.id}>
                <tr
                  className="cursor-pointer align-top hover:bg-muted/40"
                  onClick={toggle}
                  data-testid="flight-row"
                  data-mode={flight.mode}
                >
                  <td className="py-2 pl-2">
                    <button
                      type="button"
                      aria-expanded={isOpen}
                      aria-label={isOpen ? "Close journey" : "Open journey"}
                      onClick={(e) => {
                        e.stopPropagation();
                        toggle();
                      }}
                      className="rounded-sm text-muted-foreground hover:text-foreground"
                    >
                      {isOpen ? (
                        <ChevronDown className="size-4" />
                      ) : (
                        <ChevronRight className="size-4" />
                      )}
                    </button>
                  </td>
                  <td className="px-2 py-2 whitespace-nowrap tabular-nums">
                    {formatInvoiceDate(flight.date)}
                    <span className="block text-xs text-muted-foreground sm:hidden">
                      {airlineLine(flight)}
                    </span>
                  </td>
                  <td className="px-2 py-2">
                    <span className="flex items-start gap-1.5 font-medium">
                      <ModeIcon
                        className="mt-0.5 size-4 shrink-0 text-muted-foreground"
                        role="img"
                        aria-label={modeName(flight.mode)}
                      />
                      <span className="min-w-0">{routeLabel(flight)}</span>
                    </span>
                    <span className="block text-xs text-muted-foreground sm:hidden">
                      {flight.people.join(", ") || "Travellers not known"}
                    </span>
                    {flight.amount !== null && (
                      <span className="block text-xs tabular-nums sm:hidden">
                        {priceLabel(shownPrice(flight))}
                        {isPartShare(flight) && (
                          <span className="text-muted-foreground"> of {priceLabel(flight)}</span>
                        )}
                      </span>
                    )}
                  </td>
                  <td className="hidden px-2 py-2 sm:table-cell">{airlineLine(flight)}</td>
                  <td className="hidden px-2 py-2 sm:table-cell">
                    {flight.people.join(", ") || <span className="text-muted-foreground">—</span>}
                  </td>
                  <td className="hidden px-2 py-2 text-right whitespace-nowrap tabular-nums sm:table-cell">
                    {flight.amount === null ? (
                      <span className="text-muted-foreground">—</span>
                    ) : (
                      priceLabel(shownPrice(flight))
                    )}
                    {isPartShare(flight) && (
                      <span className="block text-xs whitespace-normal text-muted-foreground">
                        of {priceLabel(flight)}
                      </span>
                    )}
                  </td>
                </tr>
                {isOpen && (
                  <tr className="bg-muted/20">
                    <td colSpan={6} className="px-4 py-3">
                      <FlightDetail flight={flight} person={person} onChanged={onChanged} />
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function FlightDetail({
  flight,
  person,
  onChanged,
}: {
  flight: Flight;
  person: string;
  onChanged: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (editing) {
    return (
      <FlightEditor
        title={`Edit ${modeName(flight.mode).toLowerCase()}`}
        initial={flightForm(flight)}
        onCancel={() => setEditing(false)}
        onSave={async (form) => {
          const body = flightBody(form);
          if (typeof body === "string") return body;
          const result = await callApi<unknown>("PATCH", `${FLIGHTS_PATH}/${flight.id}`, body);
          if (!result.ok) return result.message;
          setEditing(false);
          onChanged();
          return null;
        }}
      />
    );
  }

  const remove = async () => {
    setBusy(true);
    setError(null);
    const result = await callApi<unknown>("DELETE", `${FLIGHTS_PATH}/${flight.id}`);
    setBusy(false);
    if (!result.ok) return setError(result.message);
    onChanged();
  };

  const details = [
    { label: "Departs", value: flight.time ?? "—" },
    flight.mode === "cab"
      ? { label: "City", value: cabPlace(flight) ?? "—" }
      : { label: flight.mode === "flight" ? "Cabin" : "Class", value: flight.cabin ?? "—" },
    { label: "Booking reference", value: flight.bookingReference ?? "—" },
    {
      label: "Distance",
      value: flight.distanceKm === null ? "—" : formatDistance(flight.distanceKm),
    },
    { label: "Price", value: priceLabel(flight) },
    ...(person && flight.shareAmount !== null
      ? [{ label: shareLabel(person), value: priceLabel(shownPrice(flight)) }]
      : []),
    {
      label: "Countries",
      value:
        [flight.from.country, flight.to.country, flight.cityPlace?.country]
          .filter((c): c is string => Boolean(c))
          .filter((c, i, all) => all.indexOf(c) === i)
          .map(countryLabel)
          .join(" → ") || "—",
    },
  ];

  return (
    <div className="flex flex-col gap-3" data-testid="flight-detail">
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3">
        {details.map((d) => (
          <div key={d.label} className="flex min-w-0 flex-col gap-0.5">
            <dt className="text-xs text-muted-foreground">{d.label}</dt>
            <dd className="truncate">{d.value}</dd>
          </div>
        ))}
      </dl>
      {flight.passengers.length > 0 && (
        <div className="flex flex-col gap-0.5">
          <p className="text-xs text-muted-foreground">As printed</p>
          <p className="text-sm">{flight.passengers.join(", ")}</p>
        </div>
      )}
      <div className="flex flex-col gap-1">
        <p className="text-xs text-muted-foreground">Documents</p>
        {flight.documents.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {flight.source === "user" ? "Added by hand" : "None"}
          </p>
        ) : (
          <ul className="flex flex-col gap-1">
            {flight.documents.map((doc) => (
              <li key={doc.id}>
                <Link
                  href={documentHref(doc)}
                  className="inline-flex items-center gap-1.5 text-sm underline-offset-2 hover:underline"
                >
                  <FileText className="size-4 text-muted-foreground" aria-hidden />
                  {doc.filename ?? "Document"}
                  <span className="text-xs text-muted-foreground">
                    · {documentKindLabel(doc.docKind)}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      <div className="flex gap-2">
        <Button type="button" size="sm" variant="outline" onClick={() => setEditing(true)}>
          Edit
        </Button>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          disabled={busy}
          onClick={() => void remove()}
        >
          {busy && <Loader2 className="animate-spin" aria-hidden />}
          Remove
        </Button>
      </div>
    </div>
  );
}

function FlightEditor({
  title,
  initial,
  onSave,
  onCancel,
}: {
  title: string;
  initial: FlightForm;
  onSave: (form: FlightForm) => Promise<string | null>;
  onCancel: () => void;
}) {
  const [form, setForm] = useState<FlightForm>(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = (key: keyof FlightForm) => (value: string) => setForm({ ...form, [key]: value });
  const { mode } = form;
  const cab = mode === "cab";

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const message = await onSave(form);
    setBusy(false);
    if (message) setError(message);
  };

  const field = (
    key: Exclude<keyof FlightForm, "mode">,
    label: string,
    props: ComponentProps<typeof Input> = {},
  ) => (
    <div className="flex min-w-0 flex-col gap-1.5">
      <Label htmlFor={`flight-${key}`}>{label}</Label>
      <Input
        id={`flight-${key}`}
        value={form[key]}
        onChange={(e) => set(key)(e.target.value)}
        {...props}
      />
    </div>
  );

  return (
    <form
      onSubmit={(e) => void submit(e)}
      className="flex flex-col gap-4 rounded-xl border bg-background p-4"
      aria-label={title}
      onClick={(e) => e.stopPropagation()}
    >
      <h2 className="text-base font-semibold">{title}</h2>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <div className="flex min-w-0 flex-col gap-1.5">
          <Label htmlFor="flight-mode">How</Label>
          <NativeSelect
            id="flight-mode"
            value={mode}
            onChange={(e) => setForm({ ...form, mode: e.target.value as Mode })}
          >
            {MODES.map((m) => (
              <option key={m} value={m}>
                {modeName(m)}
              </option>
            ))}
          </NativeSelect>
        </div>
        {field("date", "Date", { type: "date", required: true })}
        {field("time", "Departs", { type: "time" })}
        {mode === "flight" && field("flightNumber", "Flight number", { placeholder: "EK 501" })}
        {mode === "train" && field("flightNumber", "Train number", { placeholder: "12951" })}
        {field("airline", mode === "flight" ? "Airline" : "Operator", {
          placeholder: { flight: "Emirates", train: "Indian Railways", bus: "RTA", cab: "Uber" }[
            mode
          ],
        })}
        {cab && field("city", "City", { placeholder: "Dubai" })}
        {field("origin", cab ? "Pickup" : "From", {
          placeholder: { flight: "DXB", train: "NDLS", bus: "Dubai", cab: "Marina Mall" }[mode],
        })}
        {field("destination", cab ? "Drop-off" : "To", {
          placeholder: { flight: "BOM", train: "BBS", bus: "Abu Dhabi", cab: "Airport" }[mode],
        })}
        {!cab &&
          field("cabin", mode === "flight" ? "Cabin" : "Class", {
            placeholder: { flight: "Economy", train: "3A", bus: "Sleeper", cab: "" }[mode],
          })}
        {!cab && field("bookingReference", "Booking reference")}
        {field("amount", "Price", { inputMode: "decimal", placeholder: "1250.00" })}
        {field("currency", "Currency", { placeholder: "AED", maxLength: 3 })}
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="flight-passengers">Travellers, one per line</Label>
        <textarea
          id="flight-passengers"
          value={form.passengers}
          onChange={(e) => set("passengers")(e.target.value)}
          rows={3}
          className="min-w-0 rounded-lg border border-input bg-transparent px-2.5 py-1.5 text-base outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 md:text-sm dark:bg-input/30"
        />
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      <div className="flex gap-2">
        <Button type="submit" disabled={busy}>
          {busy && <Loader2 className="animate-spin" aria-hidden />}
          Save
        </Button>
        <Button type="button" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
