"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { Pencil, Undo2, X } from "lucide-react";

import { DisplayCurrencyBadge } from "@/components/invoices/display-currency-badge";
import { ROLE_COLOURS, TripSplit } from "@/components/insights/trips";
import { NumberCard, Panel } from "@/components/overview/panels";
import { BackLink, useBackTarget, useOrigin } from "@/components/shell/back-link";
import { useRestoreOnReturn } from "@/components/shell/return-place";
import { useViewAs } from "@/components/shell/view-as";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { callApi } from "@/lib/api";
import { formatInvoiceDate } from "@/lib/invoices";
import {
  ROLE_LABELS,
  daysLabel,
  itemAmount,
  itemsLabel,
  parseTripDetail,
  tripHref,
  tripPath,
  tripTitle,
  type TripDetail as Detail,
  type TripItem,
} from "@/lib/trips";
import { withFrom } from "@/lib/origin";

const NAME_MAX = 200;

/**
 * One trip (S-22.3): its total and split, and the invoices in it. The user can rename it, take
 * items out (and put them back), and move some items to a new trip. Read-only during view-as.
 */
export function TripDetail() {
  const back = useBackTarget("/insights");
  const origin = useOrigin();
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const readOnly = useViewAs() !== null;
  const [data, setData] = useState<Detail | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Back from an invoice opened here (S-34.10).
  useRestoreOnReturn(data !== null || error !== null);
  const [renaming, setRenaming] = useState(false);
  const [name, setName] = useState("");
  const [splitting, setSplitting] = useState(false);
  const [chosen, setChosen] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const year = new Date().getFullYear();

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", tripPath(id)).then((result) => {
      if (!live) return;
      if (result.ok) {
        setData(parseTripDetail(result.data));
        setError(null);
      } else {
        setError(result.message);
      }
    });
    return () => {
      live = false;
    };
  }, [id]);

  async function change(
    method: "PATCH" | "POST" | "DELETE",
    path: string,
    body?: unknown,
  ): Promise<Detail | null> {
    setBusy(true);
    const result = await callApi<unknown>(method, path, body);
    setBusy(false);
    if (!result.ok) {
      setError(result.message);
      return null;
    }
    setError(null);
    if (method === "DELETE") {
      const again = await callApi<unknown>("GET", tripPath(id));
      if (again.ok) setData(parseTripDetail(again.data));
      return null;
    }
    return parseTripDetail(result.data);
  }

  async function rename(event: React.FormEvent) {
    event.preventDefault();
    const updated = await change("PATCH", tripPath(id), { name: name.trim() || null });
    if (updated) {
      setData(updated);
      setRenaming(false);
    }
  }

  async function split() {
    const created = await change("POST", `${tripPath(id)}/split`, { item_ids: chosen });
    if (created) router.push(withFrom(tripHref(created.trip.id), back.href));
  }

  async function putBack(item: TripItem) {
    const updated = await change(
      "POST",
      `${tripPath(id)}/items`,
      item.invoiceId ? { invoice_id: item.invoiceId } : { txn_id: item.id },
    );
    if (updated) setData(updated);
  }

  const currency = data?.displayCurrency ?? "AED";
  const counted = data?.items.filter((i) => !i.removed) ?? [];
  const removed = data?.items.filter((i) => i.removed) ?? [];
  const title = data ? tripTitle(data.trip, year) : "";

  function row(item: TripItem) {
    const checkable = splitting && !item.removed;
    const content = (
      <>
        <span
          className={`mt-1.5 size-2 shrink-0 rounded-full ${ROLE_COLOURS[item.role]}`}
          aria-hidden
        />
        <span className="min-w-0 flex-1">
          {item.invoiceId ? (
            <Link
              href={withFrom(`/invoices/${encodeURIComponent(item.invoiceId)}`, origin)}
              className="block truncate font-medium hover:underline"
            >
              {item.merchant ?? "Unknown merchant"}
            </Link>
          ) : (
            <span className="block truncate font-medium">
              {item.merchant ?? "Unknown merchant"}
            </span>
          )}
          <span className="text-xs text-muted-foreground">
            {formatInvoiceDate(item.date)} · {ROLE_LABELS[item.role]}
            {item.docKind === "refund" ? " · Refund" : ""}
            {item.invoiceId ? "" : " · From a statement"}
          </span>
        </span>
        <span className="shrink-0 text-right tabular-nums whitespace-nowrap">
          {itemAmount(item, currency)}
        </span>
      </>
    );
    return (
      <li key={item.id} className="flex items-start gap-3 py-2" data-testid="trip-item">
        {checkable && (
          <input
            type="checkbox"
            className="mt-1 size-4 shrink-0"
            checked={chosen.includes(item.id)}
            onChange={() =>
              setChosen((now) =>
                now.includes(item.id) ? now.filter((c) => c !== item.id) : [...now, item.id],
              )
            }
            aria-label={`Move ${item.merchant ?? "this item"}`}
          />
        )}
        {content}
        {!readOnly && !splitting && !item.removed && (
          <Button
            variant="ghost"
            size="icon-sm"
            disabled={busy}
            aria-label={`Take ${item.merchant ?? "this item"} out of the trip`}
            title="Take out of the trip"
            onClick={() => void change("DELETE", `${tripPath(id)}/items/${item.id}`)}
          >
            <X />
          </Button>
        )}
        {!readOnly && item.removed && (
          <Button
            variant="ghost"
            size="sm"
            disabled={busy}
            onClick={() => void putBack(item)}
            data-testid="trip-put-back"
          >
            <Undo2 />
            Put back
          </Button>
        )}
      </li>
    );
  }

  return (
    <div className="flex flex-col gap-4" aria-busy={data === null && error === null}>
      <BackLink target={back} />

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      {data && (
        <>
          <div className="flex flex-col gap-1">
            {renaming ? (
              <form onSubmit={(e) => void rename(e)} className="flex flex-wrap items-center gap-2">
                <Input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  maxLength={NAME_MAX}
                  placeholder={tripTitle({ ...data.trip, name: null }, year)}
                  aria-label="Trip name"
                  className="max-w-sm"
                  autoFocus
                />
                <Button type="submit" size="sm" disabled={busy}>
                  Save
                </Button>
                <Button type="button" variant="ghost" size="sm" onClick={() => setRenaming(false)}>
                  Cancel
                </Button>
              </form>
            ) : (
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-xl font-semibold" data-testid="trip-name">
                  {title}
                </h1>
                {!readOnly && (
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label="Rename trip"
                    title="Rename"
                    onClick={() => {
                      setName(data.trip.name ?? "");
                      setRenaming(true);
                    }}
                  >
                    <Pencil />
                  </Button>
                )}
                <DisplayCurrencyBadge currency={currency} />
              </div>
            )}
            <p className="text-sm text-muted-foreground">
              {formatInvoiceDate(data.trip.startDate)} to {formatInvoiceDate(data.trip.endDate)} ·{" "}
              {daysLabel(data.trip.startDate, data.trip.endDate)} · {itemsLabel(data.trip)}
            </p>
          </div>

          <div className="grid gap-3 sm:grid-cols-[minmax(0,14rem)_1fr]">
            <NumberCard
              label="Total"
              value={data.trip.total}
              currency={currency}
              testId="trip-total"
            />
            <div className="rounded-xl border p-4">
              <TripSplit trip={data.trip} currency={currency} />
            </div>
          </div>

          <Panel
            testId="trip-items"
            title={
              <span className="flex items-center justify-between gap-3">
                <span>In this trip</span>
                {!readOnly && counted.length > 1 && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => {
                      setSplitting((on) => !on);
                      setChosen([]);
                    }}
                    data-testid="trip-split-toggle"
                  >
                    {splitting ? "Cancel" : "Split trip"}
                  </Button>
                )}
              </span>
            }
          >
            {splitting && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-muted/50 px-3 py-2 text-sm">
                <span>Choose the items to move to a new trip.</span>
                <Button
                  size="sm"
                  disabled={busy || chosen.length === 0 || chosen.length >= counted.length}
                  onClick={() => void split()}
                  data-testid="trip-split"
                >
                  Move to a new trip
                </Button>
              </div>
            )}
            {counted.length === 0 ? (
              <p className="text-sm text-muted-foreground">Nothing in this trip any more.</p>
            ) : (
              <ul className="divide-y text-sm">{counted.map(row)}</ul>
            )}
          </Panel>

          {removed.length > 0 && (
            <Panel title="Taken out" testId="trip-removed">
              <p className="-mt-1 text-xs text-muted-foreground">
                Not counted in this trip, and never added back on its own.
              </p>
              <ul className="divide-y text-sm text-muted-foreground">{removed.map(row)}</ul>
            </Panel>
          )}
        </>
      )}
    </div>
  );
}
