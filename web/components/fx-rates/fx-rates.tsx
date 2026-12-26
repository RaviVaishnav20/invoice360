"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Plus, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { SortableHeader } from "@/components/ui/sortable-header";
import { callApi } from "@/lib/api";
import {
  describeRate,
  formatDay,
  isCurrencyCode,
  parseConvertedRate,
  parseFxOverview,
  trimRate,
  type FxOverview,
  type ManualRate,
} from "@/lib/fx-rates";
import { sortRows, type SortColumn } from "@/lib/sort";
import { useUrlSort } from "@/lib/use-url-sort";

const SORT_KEYS = ["date", "currency", "rate"] as const;
const SORT: Record<(typeof SORT_KEYS)[number], SortColumn<ManualRate>> = {
  date: { kind: "date", value: (r) => r.rateDate },
  currency: { kind: "text", value: (r) => r.currency },
  rate: { kind: "number", value: (r) => r.aedPerUnit },
};

/** The Exchange rates tab (S-12.1): ECB status, rates entered by hand, and a rate check. */
export function FxRates() {
  const [overview, setOverview] = useState<FxOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    const result = await callApi<unknown>("GET", "/admin/fx-rates");
    if (result.ok) setOverview(parseFxOverview(result.data));
    else setError(result.message);
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loads once on mount
    void load();
  }, [load]);

  async function change(call: () => Promise<{ ok: boolean; message?: string }>, done: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    const result = await call();
    setBusy(false);
    if (!result.ok) {
      setError(result.message ?? "Something went wrong.");
      return false;
    }
    setNotice(done);
    await load();
    return true;
  }

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-xl font-semibold">Exchange rates</h1>
        <p className="text-sm text-muted-foreground">
          {overview === null
            ? "Loading…"
            : overview.latestEcbDate
              ? `ECB rates up to ${formatDay(overview.latestEcbDate)}, for ${overview.ecbCurrencies.length} currencies. AED is pegged at 3.6725 per USD.`
              : "No ECB rates yet. Run make fx-backfill FROM=2015-01-01."}
        </p>
      </div>

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="text-sm text-muted-foreground">
          {notice}
        </p>
      )}

      <ManualRatesCard
        overview={overview}
        busy={busy}
        onAdd={(currency, rateDate, aedPerUnit) =>
          change(
            () =>
              callApi("POST", "/admin/fx-rates", {
                currency: currency.trim().toUpperCase(),
                rate_date: rateDate,
                aed_per_unit: aedPerUnit.trim(),
              }),
            `Saved the ${currency.trim().toUpperCase()} rate for ${formatDay(rateDate)}.`,
          )
        }
        onRemove={(id, label) => {
          if (!window.confirm(`Remove the ${label} rate?`)) return;
          void change(
            () => callApi("DELETE", `/admin/fx-rates/${encodeURIComponent(id)}`),
            `Removed the ${label} rate.`,
          );
        }}
      />

      <CheckRateCard />
    </div>
  );
}

function ManualRatesCard({
  overview,
  busy,
  onAdd,
  onRemove,
}: {
  overview: FxOverview | null;
  busy: boolean;
  onAdd: (currency: string, rateDate: string, aedPerUnit: string) => Promise<boolean>;
  onRemove: (id: string, label: string) => void;
}) {
  const [currency, setCurrency] = useState("");
  const [rateDate, setRateDate] = useState("");
  const [aedPerUnit, setAedPerUnit] = useState("");
  const [sort, sortBy] = useUrlSort(SORT_KEYS);
  const header = { state: sort, onSort: sortBy };
  const valid = isCurrencyCode(currency) && rateDate !== "" && Number(aedPerUnit) > 0;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!valid) return;
    if (await onAdd(currency, rateDate, aedPerUnit)) {
      setCurrency("");
      setAedPerUnit("");
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Rates entered by hand</CardTitle>
        <CardDescription>
          For currencies ECB doesn&apos;t cover. A rate entered here wins over ECB on the same date.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => void submit(e)}>
          <div className="flex flex-col gap-1">
            <Label htmlFor="fx-currency">Currency</Label>
            <Input
              id="fx-currency"
              value={currency}
              maxLength={3}
              placeholder="PKR"
              onChange={(e) => setCurrency(e.target.value)}
              className="w-24 uppercase"
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="fx-date">Date</Label>
            <Input
              id="fx-date"
              type="date"
              value={rateDate}
              onChange={(e) => setRateDate(e.target.value)}
              className="w-44"
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="fx-rate">AED per 1 unit</Label>
            <Input
              id="fx-rate"
              inputMode="decimal"
              value={aedPerUnit}
              placeholder="0.0132"
              onChange={(e) => setAedPerUnit(e.target.value)}
              className="w-36"
            />
          </div>
          <Button type="submit" variant="outline" disabled={busy || !valid}>
            <Plus aria-hidden />
            Save rate
          </Button>
        </form>

        <div className="overflow-x-auto rounded-xl border">
          <table className="w-full text-sm" aria-busy={overview === null}>
            <thead className="bg-muted/50 text-left">
              <tr>
                <SortableHeader
                  {...header}
                  label="Date"
                  sortKey="date"
                  className="px-3 py-2 font-medium"
                />
                <SortableHeader
                  {...header}
                  label="Currency"
                  sortKey="currency"
                  className="px-3 py-2 font-medium"
                />
                <SortableHeader
                  {...header}
                  label="AED per unit"
                  sortKey="rate"
                  numeric
                  className="px-3 py-2 font-medium"
                />
                <th className="px-3 py-2">
                  <span className="sr-only">Remove</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {sortRows(overview?.manual ?? [], SORT, sort).map((r) => (
                <tr key={r.id} data-testid="fx-manual-row" className="border-t">
                  <td className="px-3 py-2 whitespace-nowrap">{formatDay(r.rateDate)}</td>
                  <td className="px-3 py-2 font-mono">{r.currency}</td>
                  <td className="px-3 py-2 text-right tabular-nums">{trimRate(r.aedPerUnit)}</td>
                  <td className="px-3 py-2 text-right">
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={busy}
                      aria-label={`Remove the ${r.currency} rate of ${formatDay(r.rateDate)}`}
                      onClick={() => onRemove(r.id, `${r.currency} ${formatDay(r.rateDate)}`)}
                    >
                      <Trash2 aria-hidden />
                    </Button>
                  </td>
                </tr>
              ))}
              {overview?.manual.length === 0 && (
                <tr>
                  <td colSpan={4} className="px-3 py-6 text-center text-muted-foreground">
                    No rates entered by hand.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </CardContent>
    </Card>
  );
}

function CheckRateCard() {
  const [on, setOn] = useState("");
  const [from, setFrom] = useState("INR");
  const [to, setTo] = useState("AED");
  const [answer, setAnswer] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const valid = on !== "" && isCurrencyCode(from) && isCurrencyCode(to);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!valid) return;
    setChecking(true);
    const query = new URLSearchParams({ on, from: from.trim(), to: to.trim() });
    const result = await callApi<unknown>("GET", `/admin/fx-rates/convert?${query.toString()}`);
    setChecking(false);
    if (!result.ok) {
      setAnswer(result.status === 404 ? "No rate for this date." : result.message);
      return;
    }
    const rate = parseConvertedRate(result.data);
    setAnswer(rate ? describeRate(rate) : "No rate for this date.");
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Check a rate</CardTitle>
        <CardDescription>
          The rate a document of this date would use: its own day, or the closest earlier one.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => void submit(e)}>
          <div className="flex flex-col gap-1">
            <Label htmlFor="fx-check-date">Date</Label>
            <Input
              id="fx-check-date"
              type="date"
              value={on}
              onChange={(e) => setOn(e.target.value)}
              className="w-44"
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="fx-check-from">From</Label>
            <Input
              id="fx-check-from"
              value={from}
              maxLength={3}
              onChange={(e) => setFrom(e.target.value)}
              className="w-24 uppercase"
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="fx-check-to">To</Label>
            <Input
              id="fx-check-to"
              value={to}
              maxLength={3}
              onChange={(e) => setTo(e.target.value)}
              className="w-24 uppercase"
            />
          </div>
          <Button type="submit" variant="outline" disabled={checking || !valid}>
            Check
          </Button>
        </form>
        {answer && (
          <p role="status" data-testid="fx-check-answer" className="text-sm tabular-nums">
            {answer}
          </p>
        )}
      </CardContent>
    </Card>
  );
}
