"use client";

import {
  Fragment,
  useCallback,
  useEffect,
  useState,
  type ComponentProps,
  type FormEvent,
} from "react";
import Link from "next/link";
import { ChevronDown, ChevronRight, FileText, Loader2, Plane, Plus } from "lucide-react";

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
  byYear,
  documentHref,
  documentKindLabel,
  EMPTY_FORM,
  flightBody,
  flightForm,
  flightsLabel,
  FLIGHTS_PATH,
  formatDistance,
  NO_FILTERS,
  parseFlight,
  parseTravel,
  priceLabel,
  routeLabel,
  travelPath,
  type Flight,
  type FlightForm,
  type Travel,
  type TravelFilters,
} from "@/lib/travel";
import { useUrlSort } from "@/lib/use-url-sort";

const SORT_KEYS = ["date", "route", "airline", "travellers", "price"] as const;
type SortKey = (typeof SORT_KEYS)[number];

const COLUMNS: Record<SortKey, SortColumn<Flight>> = {
  date: { kind: "date", value: (f) => `${f.date}T${f.time ?? "00:00"}` },
  route: { kind: "text", value: (f) => routeLabel(f) },
  airline: { kind: "text", value: (f) => airlineLine(f) },
  travellers: { kind: "text", value: (f) => f.people.join(", ") },
  price: { kind: "number", value: (f) => f.amountAed ?? null },
};

/**
 * Travel (S-34.20): every flight the user has taken, from flight tickets, boarding passes,
 * itineraries and airline emails, or added by hand. Totals and a count by year sit on top; the
 * list is grouped by year, and each flight opens to show its documents, and to edit or remove it.
 * Never shown during "view as".
 */
export function TravelPage() {
  const [filters, setFilters] = useState<TravelFilters>(NO_FILTERS);
  const [travel, setTravel] = useState<Travel | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loads, setLoads] = useState(0);
  const [adding, setAdding] = useState(false);
  const reload = useCallback(() => setLoads((n) => n + 1), []);
  const [sort, sortBy] = useUrlSort(SORT_KEYS);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", travelPath(filters)).then((result) => {
      if (!live) return;
      if (!result.ok) return setError(result.message);
      setError(null);
      setTravel(parseTravel(result.data));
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
            Every flight from your tickets, boarding passes and airline emails.
          </p>
        </div>
        {!adding && (
          <Button type="button" variant="outline" onClick={() => setAdding(true)}>
            <Plus aria-hidden />
            Add flight
          </Button>
        )}
      </div>

      {adding && (
        <FlightEditor
          title="Add a flight"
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
          <p className="text-sm font-medium">No flights yet</p>
          <p className="max-w-md text-sm text-muted-foreground">
            Upload an e-ticket or boarding pass, or search{" "}
            <Link href="/email" className="underline">
              Email
            </Link>{" "}
            for &ldquo;Airline emails since 2017&rdquo;.
          </p>
        </div>
      ) : (
        <>
          <Filters travel={travel} filters={filters} onChange={setFilters} />
          <Totals travel={travel} />
          <Timeline
            travel={travel}
            year={filters.year}
            onYear={(year) => setFilters({ ...filters, year })}
          />
          {travel.flights.length === 0 ? (
            <p className="text-sm text-muted-foreground">No flights match these filters.</p>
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
                      · {flightsLabel(group.flights.length)}
                    </span>
                  </h2>
                  <FlightTable rows={rows} sort={sort} onSort={sortBy} onChanged={reload} />
                </section>
              );
            })
          )}
        </>
      )}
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
  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-4" aria-label="Filters" role="group">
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

function Totals({ travel }: { travel: Travel }) {
  const { totals } = travel;
  const figures = [
    { label: "Flights", value: totals.flights.toLocaleString("en-GB") },
    { label: "Countries", value: totals.countries.toLocaleString("en-GB") },
    { label: "Airlines", value: totals.airlines.toLocaleString("en-GB") },
    { label: "Distance", value: formatDistance(totals.distanceKm) },
  ];
  return (
    <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4" data-testid="travel-totals">
      {figures.map((f) => (
        <div key={f.label} className="flex flex-col gap-0.5 rounded-xl border p-3">
          <dt className="text-xs text-muted-foreground">{f.label}</dt>
          <dd className="text-lg font-semibold tabular-nums">{f.value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Flights per year as bars; a click shows that year only, a second click every year. */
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
    <section aria-label="Flights by year" className="rounded-xl border p-4" data-testid="timeline">
      <div className="flex h-28 items-end gap-2 overflow-x-auto">
        {years.map((y) => {
          const active = year === String(y.year);
          return (
            <button
              key={y.year}
              type="button"
              onClick={() => onYear(active ? "" : String(y.year))}
              aria-pressed={active}
              aria-label={`${y.year}: ${flightsLabel(y.flights)}`}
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
  sort,
  onSort,
  onChanged,
}: {
  rows: Flight[];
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
      <table className="w-full text-sm">
        <thead className="hidden bg-muted/40 text-left text-xs text-muted-foreground sm:table-header-group">
          <tr>
            <th scope="col" className="w-8" aria-label="Open" />
            {header("date", "Date")}
            {header("route", "Route")}
            {header("airline", "Airline")}
            {header("travellers", "Travellers")}
            {header("price", "Price", true)}
          </tr>
        </thead>
        <tbody className="divide-y">
          {rows.map((flight) => {
            const isOpen = open === flight.id;
            const toggle = () => setOpen(isOpen ? null : flight.id);
            return (
              <Fragment key={flight.id}>
                <tr
                  className="cursor-pointer align-top hover:bg-muted/40"
                  onClick={toggle}
                  data-testid="flight-row"
                >
                  <td className="py-2 pl-2">
                    <button
                      type="button"
                      aria-expanded={isOpen}
                      aria-label={isOpen ? "Close flight" : "Open flight"}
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
                    <span className="font-medium">{routeLabel(flight)}</span>
                    <span className="block text-xs text-muted-foreground sm:hidden">
                      {flight.people.join(", ") || "Travellers not known"}
                    </span>
                  </td>
                  <td className="hidden px-2 py-2 sm:table-cell">{airlineLine(flight)}</td>
                  <td className="hidden px-2 py-2 sm:table-cell">
                    {flight.people.join(", ") || <span className="text-muted-foreground">—</span>}
                  </td>
                  <td className="hidden px-2 py-2 text-right whitespace-nowrap tabular-nums sm:table-cell">
                    {flight.amount === null ? (
                      <span className="text-muted-foreground">—</span>
                    ) : (
                      priceLabel(flight)
                    )}
                  </td>
                </tr>
                {isOpen && (
                  <tr className="bg-muted/20">
                    <td colSpan={6} className="px-4 py-3">
                      <FlightDetail flight={flight} onChanged={onChanged} />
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

function FlightDetail({ flight, onChanged }: { flight: Flight; onChanged: () => void }) {
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (editing) {
    return (
      <FlightEditor
        title="Edit flight"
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
    { label: "Cabin", value: flight.cabin ?? "—" },
    { label: "Booking reference", value: flight.bookingReference ?? "—" },
    {
      label: "Distance",
      value: flight.distanceKm === null ? "—" : formatDistance(flight.distanceKm),
    },
    { label: "Price", value: priceLabel(flight) },
    {
      label: "Countries",
      value:
        [flight.from.country, flight.to.country]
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

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const message = await onSave(form);
    setBusy(false);
    if (message) setError(message);
  };

  const field = (
    key: keyof FlightForm,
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
        {field("date", "Date", { type: "date", required: true })}
        {field("time", "Departs", { type: "time" })}
        {field("flightNumber", "Flight number", { placeholder: "EK 501" })}
        {field("airline", "Airline", { placeholder: "Emirates" })}
        {field("origin", "From", { placeholder: "DXB" })}
        {field("destination", "To", { placeholder: "BOM" })}
        {field("cabin", "Cabin", { placeholder: "Economy" })}
        {field("bookingReference", "Booking reference")}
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
