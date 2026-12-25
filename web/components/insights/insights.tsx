"use client";

import { useEffect, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { useRestoreOnReturn } from "@/components/shell/return-place";
import { DisplayCurrencyBadge } from "@/components/invoices/display-currency-badge";
import { DiningPanel } from "@/components/insights/dining";
import { PlatformsPanel, TopMerchantsPanel } from "@/components/insights/merchants";
import { TaxPanel } from "@/components/insights/tax";
import { TripsPanel } from "@/components/insights/trips";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { callApi } from "@/lib/api";
import {
  DEFAULT_INSIGHTS_RANGE,
  DINING_PATH,
  MERCHANTS_PATH,
  TAX_PATH,
  insightsPath,
  insightsRangeFromParams,
  insightsRangeToParams,
  parseDining,
  parseMerchants,
  parseTax,
  type Dining,
  type InsightsRange,
  type Merchants,
  type TaxPaid,
} from "@/lib/insights";

type Loaded = { path: string; dining: Dining; merchants: Merchants; tax: TaxPaid };

/**
 * The Insights tab: dining, top merchants and platforms (S-23.1) and tax paid (S-23.2) for a date
 * range kept in the URL, then trips (S-22.3), which have their own dates. Every sum is worked out by the API.
 */
export function Insights() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const range = insightsRangeFromParams(new URLSearchParams(searchParams.toString()));
  const diningPath = insightsPath(DINING_PATH, range);
  const merchantsPath = insightsPath(MERCHANTS_PATH, range);
  const taxPath = insightsPath(TAX_PATH, range);

  const [data, setData] = useState<Loaded | null>(null);
  const [error, setError] = useState<{ path: string; message: string } | null>(null);
  // Coming back from a detail page opens the list where it was left (S-34.10).
  useRestoreOnReturn(data !== null || error !== null);

  function go(next: InsightsRange) {
    const query = insightsRangeToParams(next).toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  }

  useEffect(() => {
    let live = true;
    void Promise.all([
      callApi<unknown>("GET", diningPath),
      callApi<unknown>("GET", merchantsPath),
      callApi<unknown>("GET", taxPath),
    ]).then(([dining, merchants, tax]) => {
      if (!live) return;
      if (dining.ok && merchants.ok && tax.ok) {
        setData({
          path: diningPath,
          dining: parseDining(dining.data),
          merchants: parseMerchants(merchants.data),
          tax: parseTax(tax.data),
        });
        setError(null);
      } else {
        const failed = [dining, merchants, tax].find((r) => !r.ok);
        setError({ path: diningPath, message: failed && !failed.ok ? failed.message : "" });
      }
    });
    return () => {
      live = false;
    };
  }, [diningPath, merchantsPath, taxPath]);

  const loading = data?.path !== diningPath && error?.path !== diningPath;
  const isFiltered = Boolean(range.dateFrom || range.dateTo);

  return (
    <div className="flex flex-col gap-4" aria-busy={loading}>
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold">Insights</h1>
        {data && <DisplayCurrencyBadge currency={data.dining.displayCurrency} />}
      </div>

      <form
        className="grid grid-cols-2 gap-3 sm:grid-cols-4"
        onSubmit={(e) => e.preventDefault()}
        aria-label="Date range"
      >
        <div className="flex flex-col gap-1">
          <Label htmlFor="insights-from">From</Label>
          <Input
            id="insights-from"
            type="date"
            value={range.dateFrom || data?.dining.dateFrom || ""}
            onChange={(e) => go({ ...range, dateFrom: e.target.value })}
          />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="insights-to">To</Label>
          <Input
            id="insights-to"
            type="date"
            value={range.dateTo || data?.dining.dateTo || ""}
            onChange={(e) => go({ ...range, dateTo: e.target.value })}
          />
        </div>
        {isFiltered && (
          <div className="flex items-end">
            <Button type="button" variant="ghost" onClick={() => go(DEFAULT_INSIGHTS_RANGE)}>
              Last 12 months
            </Button>
          </div>
        )}
      </form>

      {error && error.path === diningPath && (
        <p role="alert" className="text-sm text-destructive">
          {error.message}
        </p>
      )}
      {data === null && error === null && <p className="text-sm text-muted-foreground">Loading…</p>}

      {data && (
        <>
          <DiningPanel data={data.dining} />
          <div className="grid gap-4 lg:grid-cols-2">
            <TopMerchantsPanel data={data.merchants} />
            <PlatformsPanel data={data.merchants} />
          </div>
          <TaxPanel data={data.tax} range={range} />
        </>
      )}

      <TripsPanel />
    </div>
  );
}
