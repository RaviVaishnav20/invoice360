"use client";

import { useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";

import { BackLink } from "@/components/shell/back-link";
import { InsightsRangeForm } from "@/components/insights/range-form";
import { TaxPanel } from "@/components/insights/tax";
import { callApi } from "@/lib/api";
import {
  TAX_PATH,
  insightsPath,
  insightsRangeFromParams,
  insightsRangeToParams,
  parseTax,
  type TaxPaid,
} from "@/lib/insights";

/**
 * Tax paid, month by month (S-23.2), on its own page since Insights became one screen (S-34.17):
 * one table per country and currency, sortable, and the CSV. Same range as Insights.
 */
export function TaxPage() {
  const searchParams = useSearchParams();
  const range = insightsRangeFromParams(new URLSearchParams(searchParams.toString()));
  const path = insightsPath(TAX_PATH, range);
  const query = insightsRangeToParams(range).toString();
  const back = { href: query ? `/insights?${query}` : "/insights", label: "Back to Insights" };

  const [data, setData] = useState<{ path: string; tax: TaxPaid } | null>(null);
  const [error, setError] = useState<{ path: string; message: string } | null>(null);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", path).then((result) => {
      if (!live) return;
      if (result.ok) {
        setData({ path, tax: parseTax(result.data) });
        setError(null);
      } else {
        setError({ path, message: result.message });
      }
    });
    return () => {
      live = false;
    };
  }, [path]);

  const loading = data?.path !== path && error?.path !== path;
  return (
    <div className="flex flex-col gap-section" aria-busy={loading}>
      <BackLink target={back} />
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <h1 className="page-title">Tax paid</h1>
        <InsightsRangeForm range={range} shown={data?.tax ?? null} idPrefix="tax" presets={false} />
      </div>
      {error && error.path === path && (
        <p role="alert" className="text-sm text-destructive">
          {error.message}
        </p>
      )}
      {data === null && error === null && <p className="text-sm text-muted-foreground">Loading…</p>}
      {data && <TaxPanel data={data.tax} range={range} title="By country and month" />}
    </div>
  );
}
