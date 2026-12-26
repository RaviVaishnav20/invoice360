"use client";

import { useCallback, useEffect, useState } from "react";
import { ChevronRight } from "lucide-react";

import { FromLink } from "@/components/shell/back-link";
import { Panel } from "@/components/overview/panels";
import { useViewAs } from "@/components/shell/view-as";
import { Button } from "@/components/ui/button";
import { callApi } from "@/lib/api";
import { shownAmount } from "@/lib/overview";
import {
  ROLE_LABELS,
  TRIPS_PATH,
  daysLabel,
  itemsLabel,
  parseTrips,
  splitShares,
  tripHref,
  tripTitle,
  type Trip,
  type TripRole,
  type Trips as TripsData,
} from "@/lib/trips";

const ROLES: TripRole[] = ["flight", "hotel", "local"];
// Darkest for flights, lightest for local spend: the order the legend reads in.
export const ROLE_COLOURS: Record<TripRole, string> = {
  flight: "bg-(--chart-4)",
  hotel: "bg-(--chart-2)",
  local: "bg-(--chart-1)",
};

/** A trip's flights / hotel / local split: a bar, and the amounts under it. */
export function TripSplit({ trip, currency }: { trip: Trip; currency: string }) {
  const shares = splitShares(trip);
  const parts = { flight: trip.flights, hotel: trip.hotel, local: trip.local };
  return (
    <div className="flex flex-col gap-2">
      <div
        className="flex h-2 w-full gap-px overflow-hidden rounded-full bg-muted"
        aria-hidden
        data-testid="trip-split-bar"
      >
        {ROLES.filter((role) => shares[role] > 0).map((role) => (
          <span key={role} className={ROLE_COLOURS[role]} style={{ width: `${shares[role]}%` }} />
        ))}
      </div>
      <dl className="grid grid-cols-3 gap-2 text-xs">
        {ROLES.map((role) => (
          <div key={role} className="min-w-0" data-testid={`trip-${role}`}>
            <dt className="flex items-center gap-1.5 text-muted-foreground">
              <span className={`size-2 shrink-0 rounded-full ${ROLE_COLOURS[role]}`} aria-hidden />
              {ROLE_LABELS[role]}
            </dt>
            <dd className="mt-0.5 truncate font-medium tabular-nums">
              {shownAmount(parts[role], currency)}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

/**
 * Trips in Insights (S-22.3): each trip's name, dates, total and its flights / hotel / local split,
 * newest first. Two or more can be merged. Every sum is worked out by the API.
 */
export function TripsPanel({ className }: { className?: string }) {
  const viewAs = useViewAs();
  const readOnly = viewAs !== null;
  const [data, setData] = useState<TripsData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [merging, setMerging] = useState(false);
  const [chosen, setChosen] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const year = new Date().getFullYear();

  const load = useCallback(async () => {
    const result = await callApi<unknown>("GET", TRIPS_PATH);
    if (result.ok) {
      setData(parseTrips(result.data));
      setError(null);
    } else {
      setError(result.message);
    }
  }, []);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", TRIPS_PATH).then((result) => {
      if (!live) return;
      if (result.ok) {
        setData(parseTrips(result.data));
        setError(null);
      } else {
        setError(result.message);
      }
    });
    return () => {
      live = false;
    };
  }, []);

  function toggle(id: string) {
    setChosen((now) => (now.includes(id) ? now.filter((c) => c !== id) : [...now, id]));
  }

  async function merge() {
    setBusy(true);
    const result = await callApi<unknown>("POST", `${TRIPS_PATH}/merge`, { trip_ids: chosen });
    setBusy(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    setMerging(false);
    setChosen([]);
    await load();
  }

  const currency = data?.displayCurrency ?? "AED";
  const trips = data?.trips ?? [];

  return (
    <Panel
      testId="trips"
      className={className}
      title={
        <span className="flex items-center justify-between gap-3">
          <span>Trips</span>
          {!readOnly && trips.length > 1 && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setMerging((on) => !on);
                setChosen([]);
              }}
              data-testid="trips-merge-toggle"
            >
              {merging ? "Cancel" : "Merge trips"}
            </Button>
          )}
        </span>
      }
    >
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {data === null && error === null && <p className="text-sm text-muted-foreground">Loading…</p>}
      {data && trips.length === 0 && (
        <p className="text-sm text-muted-foreground">
          No trips yet. A flight or hotel booking starts one.
        </p>
      )}
      {merging && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-muted/50 px-3 py-2 text-sm">
          <span>Choose the trips to merge into one.</span>
          <Button
            size="sm"
            disabled={chosen.length < 2 || busy}
            onClick={() => void merge()}
            data-testid="trips-merge"
          >
            Merge {chosen.length > 1 ? chosen.length : ""} trips
          </Button>
        </div>
      )}
      {trips.length > 0 && (
        <ul className="-mx-1 flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto px-1">
          {trips.map((trip) => {
            const title = tripTitle(trip, year);
            // One line a trip; its flights, hotel and local split is on its own page.
            const body = (
              <span className="flex flex-col">
                <span className="truncate text-sm font-medium" data-testid="trip-title">
                  {title}
                </span>
                <span className="flex items-baseline justify-between gap-3 text-xs">
                  <span className="truncate text-muted-foreground">
                    {daysLabel(trip.startDate, trip.endDate)} · {itemsLabel(trip)}
                  </span>
                  <span
                    className="shrink-0 text-sm font-semibold whitespace-nowrap tabular-nums"
                    data-testid="trip-total"
                  >
                    {shownAmount(trip.total, currency)}
                  </span>
                </span>
              </span>
            );
            return (
              <li key={trip.id} data-testid="trip">
                {merging ? (
                  <label className="flex cursor-pointer gap-3 rounded-lg border px-2.5 py-2 has-checked:border-primary">
                    <input
                      type="checkbox"
                      className="mt-1 size-4 shrink-0"
                      checked={chosen.includes(trip.id)}
                      onChange={() => toggle(trip.id)}
                      aria-label={`Merge ${title}`}
                    />
                    <span className="min-w-0 flex-1">{body}</span>
                  </label>
                ) : (
                  <FromLink
                    href={tripHref(trip.id)}
                    className="group flex gap-2 rounded-lg px-2.5 py-2 hover:bg-muted/50"
                  >
                    <span className="min-w-0 flex-1">{body}</span>
                    <ChevronRight
                      className="mt-0.5 size-4 shrink-0 self-center text-muted-foreground group-hover:text-foreground"
                      aria-hidden
                    />
                  </FromLink>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </Panel>
  );
}
