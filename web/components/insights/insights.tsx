"use client";

import { useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";

import { useRestoreOnReturn } from "@/components/shell/return-place";
import { useViewAs } from "@/components/shell/view-as";
import { DisplayCurrencyBadge } from "@/components/invoices/display-currency-badge";
import { CategoryChangePanel } from "@/components/insights/category-change";
import { DiningPanel } from "@/components/insights/dining";
import { HeatmapPanel } from "@/components/insights/heatmap";
import { KpiTiles } from "@/components/insights/kpis";
import { PlatformsPanel } from "@/components/insights/platforms";
import { InsightsRangeForm } from "@/components/insights/range-form";
import { TaxSummaryPanel } from "@/components/insights/tax-summary";
import { TripsPanel } from "@/components/insights/trips";
import { callApi } from "@/lib/api";
import type { BehindContext } from "@/lib/behind";
import { NO_EXCLUSIONS } from "@/lib/exclusions";
import { formatInvoiceDate } from "@/lib/invoices";
import {
  CHANGES_PATH,
  DINING_PATH,
  MERCHANTS_PATH,
  TAX_PATH,
  insightsPath,
  insightsRangeFromParams,
  parseChanges,
  parseDining,
  noEarlierData,
  parseMerchants,
  parseTax,
  type Changes,
  type Dining,
  type Merchants,
  type TaxPaid,
} from "@/lib/insights";

type Loaded = {
  path: string;
  changes: Changes;
  dining: Dining;
  merchants: Merchants;
  tax: TaxPaid;
};

// Each grid row's height on a laptop, so the report fits one screen; panels scroll inside.
const TALL = "lg:h-84";
const SHORT = "xl:h-68";

/**
 * The Insights tab (S-34.17): what changed and why, on one screen. Headline figures against the
 * period of the same length before; change by category; when the money goes; dining, platforms
 * (S-23.1), tax paid (S-23.2) and trips (S-22.3), which have their own dates. Overview owns how
 * much and where, Recurring owns repeat purchases; nothing here repeats them. Every sum is
 * worked out by the API, and every chart opens the invoices behind it (S-34.9).
 */
export function Insights() {
  const searchParams = useSearchParams();
  const range = insightsRangeFromParams(new URLSearchParams(searchParams.toString()));
  const changesPath = insightsPath(CHANGES_PATH, range);
  const diningPath = insightsPath(DINING_PATH, range);
  const merchantsPath = insightsPath(MERCHANTS_PATH, range);
  const taxPath = insightsPath(TAX_PATH, range);
  const key = changesPath;

  const [data, setData] = useState<Loaded | null>(null);
  const [error, setError] = useState<{ path: string; message: string } | null>(null);
  const viewing = useViewAs() !== null;
  // Coming back from a detail page opens the list where it was left (S-34.10).
  useRestoreOnReturn(data !== null || error !== null);

  useEffect(() => {
    let live = true;
    void Promise.all([
      callApi<unknown>("GET", changesPath),
      callApi<unknown>("GET", diningPath),
      callApi<unknown>("GET", merchantsPath),
      callApi<unknown>("GET", taxPath),
    ]).then((results) => {
      if (!live) return;
      const [changes, dining, merchants, tax] = results;
      if (changes.ok && dining.ok && merchants.ok && tax.ok) {
        setData({
          path: changesPath,
          changes: parseChanges(changes.data),
          dining: parseDining(dining.data),
          merchants: parseMerchants(merchants.data),
          tax: parseTax(tax.data),
        });
        setError(null);
      } else {
        const failed = results.find((r) => !r.ok);
        setError({ path: changesPath, message: failed && !failed.ok ? failed.message : "" });
      }
    });
    return () => {
      live = false;
    };
  }, [changesPath, diningPath, merchantsPath, taxPath]);

  const loading = data?.path !== key && error?.path !== key;
  const changes = data?.changes ?? null;
  // What a chart's link keeps (S-34.9): the range as the API answered it; Insights has no
  // country or exclusion filters.
  const context: BehindContext = {
    ...NO_EXCLUSIONS,
    dateFrom: changes?.dateFrom ?? range.dateFrom,
    dateTo: changes?.dateTo ?? range.dateTo,
    country: "",
  };

  return (
    <div className="flex flex-col gap-section" aria-busy={loading}>
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="page-title">Insights</h1>
          {data && <DisplayCurrencyBadge currency={data.changes.displayCurrency} />}
          {changes && (
            <span className="text-xs text-muted-foreground" data-testid="compared-with">
              {noEarlierData(changes) ? (
                "No earlier data to compare"
              ) : (
                <>
                  Against {formatInvoiceDate(changes.beforeFrom)} –{" "}
                  {formatInvoiceDate(changes.beforeTo)}
                </>
              )}
            </span>
          )}
        </div>
        <InsightsRangeForm range={range} shown={changes} />
      </div>

      {error && error.path === key && (
        <p role="alert" className="text-sm text-destructive">
          {error.message}
        </p>
      )}
      {data === null && error === null && <p className="text-sm text-muted-foreground">Loading…</p>}

      {data && (
        <>
          <KpiTiles data={data.changes} />
          <div className="grid gap-4 lg:grid-cols-3">
            {/* With nothing before, every category would read as growth: not shown (S-35.6). */}
            {!noEarlierData(data.changes) && (
              <CategoryChangePanel
                data={data.changes}
                context={context}
                viewing={viewing}
                className={`lg:col-span-2 ${TALL}`}
              />
            )}
            <HeatmapPanel
              data={data.changes}
              context={context}
              viewing={viewing}
              className={noEarlierData(data.changes) ? `lg:col-span-3 ${TALL}` : TALL}
            />
          </div>
        </>
      )}
      <div className="grid gap-4 lg:grid-cols-2 xl:grid-cols-4">
        {data && (
          <>
            <DiningPanel data={data.dining} className={SHORT} />
            <PlatformsPanel data={data.merchants} className={SHORT} />
            <TaxSummaryPanel data={data.tax} range={range} className={SHORT} />
          </>
        )}
        <TripsPanel className={SHORT} />
      </div>
    </div>
  );
}
