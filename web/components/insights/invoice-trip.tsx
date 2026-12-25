"use client";

import { useEffect, useState } from "react";
import { Plane } from "lucide-react";

import { FromLink } from "@/components/shell/back-link";
import { Button } from "@/components/ui/button";
import { NativeSelect } from "@/components/ui/native-select";
import { callApi } from "@/lib/api";
import {
  TRIPS_PATH,
  invoiceTripPath,
  parseInvoiceTrip,
  parseTripDetail,
  parseTrips,
  tripHref,
  tripPath,
  tripTitle,
  type InvoiceTrip as Status,
  type Trip,
} from "@/lib/trips";

/**
 * The trip an invoice is on (S-22.3), with a link to it. One the user took out of a trip can be put
 * back, and one on no trip can be added to one of the user's trips. Read-only during view-as.
 */
export function InvoiceTrip({ invoiceId, readOnly }: { invoiceId: string; readOnly: boolean }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [trips, setTrips] = useState<Trip[]>([]);
  const [target, setTarget] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const year = new Date().getFullYear();

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", invoiceTripPath(invoiceId)).then(async (result) => {
      if (!live || !result.ok) return;
      const found = parseInvoiceTrip(result.data);
      setStatus(found);
      if (found.trip || readOnly) return;
      const list = await callApi<unknown>("GET", TRIPS_PATH);
      if (live && list.ok) setTrips(parseTrips(list.data).trips);
    });
    return () => {
      live = false;
    };
  }, [invoiceId, readOnly]);

  async function add(tripId: string) {
    setBusy(true);
    const result = await callApi<unknown>("POST", `${tripPath(tripId)}/items`, {
      invoice_id: invoiceId,
    });
    setBusy(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    const { trip } = parseTripDetail(result.data);
    setError(null);
    setStatus({ trip, removed: false });
  }

  if (!status) return null;
  const { trip, removed } = status;
  if (!trip && (readOnly || trips.length === 0)) return null;

  return (
    <div
      className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border px-4 py-3 text-sm"
      data-testid="invoice-trip"
    >
      <Plane className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      {trip ? (
        <>
          <span className="min-w-0 flex-1">
            {removed ? "Taken out of the trip " : "Part of the trip "}
            <FromLink
              href={tripHref(trip.id)}
              className="font-medium underline underline-offset-2"
              data-testid="invoice-trip-link"
            >
              {tripTitle(trip, year)}
            </FromLink>
            {removed ? ". It isn't counted in it." : "."}
          </span>
          {removed && !readOnly && (
            <Button size="sm" variant="outline" disabled={busy} onClick={() => void add(trip.id)}>
              Put back
            </Button>
          )}
        </>
      ) : (
        <>
          <label htmlFor="invoice-trip-select" className="text-muted-foreground">
            Add to a trip
          </label>
          <NativeSelect
            id="invoice-trip-select"
            value={target}
            onChange={(e) => setTarget(e.target.value)}
            className="w-auto min-w-48"
          >
            <option value="">Choose a trip</option>
            {trips.map((t) => (
              <option key={t.id} value={t.id}>
                {tripTitle(t, year)}
              </option>
            ))}
          </NativeSelect>
          <Button size="sm" disabled={!target || busy} onClick={() => void add(target)}>
            Add
          </Button>
        </>
      )}
      {error && (
        <p role="alert" className="w-full text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
