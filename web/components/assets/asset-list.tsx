"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { cn } from "cn";

import { useRestoreOnReturn } from "@/components/shell/return-place";
import { WarrantyChip } from "@/components/assets/warranty-chip";
import { callApi } from "@/lib/api";
import {
  assetFiltersFromParams,
  assetPrice,
  assetFiltersToParams,
  assetHref,
  brandModel,
  filterAssets,
  parseAssetList,
  sourceLabel,
  warrantyChip,
  type AssetFilters,
  type AssetList as List,
  type WarrantyStatus,
} from "@/lib/assets";
import { formatInvoiceDate } from "@/lib/invoices";

const STATUSES: WarrantyStatus[] = ["active", "expiring", "expired", "none"];

/**
 * The Assets and warranties tab (S-20.2): everything durable the user owns, with its warranty
 * status. Filters live in the URL.
 */
export function AssetList() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const query = searchParams.toString();
  const filters = assetFiltersFromParams(new URLSearchParams(query));

  const [data, setData] = useState<List | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Coming back from a detail page opens the list where it was left (S-34.10).
  useRestoreOnReturn(data !== null || error !== null);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", "/assets").then((result) => {
      if (!live) return;
      if (result.ok) setData(parseAssetList(result.data));
      else setError(result.message);
    });
    return () => {
      live = false;
    };
  }, []);

  function go(next: AssetFilters) {
    const q = assetFiltersToParams(next).toString();
    router.replace(q ? `${pathname}?${q}` : pathname, { scroll: false });
  }

  const rows = data ? filterAssets(data.items, filters) : [];
  const hidden = data ? data.items.filter((r) => r.status !== "owned").length : 0;

  return (
    <div className="flex flex-col gap-4">
      <h1 className="text-xl font-semibold">Assets and warranties</h1>

      {data && data.items.length > 0 && (
        <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Warranty">
          {STATUSES.map((status) => {
            const active = filters.warranty === status;
            const chip = warrantyChip(status);
            return (
              <button
                key={status}
                type="button"
                aria-pressed={active}
                data-testid={`count-${status}`}
                onClick={() => go({ ...filters, warranty: active ? "" : status })}
                className={cn(
                  "rounded-full border px-3 py-1 text-sm transition-colors",
                  active ? "border-foreground bg-foreground text-background" : "hover:bg-muted",
                )}
              >
                {chip.label}{" "}
                <span className="font-semibold tabular-nums">{data.counts[status]}</span>
              </button>
            );
          })}
          {hidden > 0 && (
            <label className="ml-auto flex items-center gap-2 text-sm text-muted-foreground">
              <input
                type="checkbox"
                className="size-4 accent-foreground"
                checked={filters.view === "all"}
                onChange={(e) => go({ ...filters, view: e.target.checked ? "all" : "owned" })}
              />
              Show sold and disposed ({hidden})
            </label>
          )}
        </div>
      )}

      {data && data.items.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Expiring soon: within {data.expiringDays} days.
        </p>
      )}

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      {!data && !error && <p className="text-sm text-muted-foreground">Loading…</p>}

      {data && rows.length === 0 && (
        <div className="rounded-xl border border-dashed p-10 text-center text-sm text-muted-foreground">
          {data.items.length === 0
            ? "No durable items yet. Laptops, phones and appliances show up here once their invoices are read."
            : "No items match this filter."}
        </div>
      )}

      {rows.length > 0 && (
        <>
          {/* Phones: one card per item. */}
          <ul className="flex flex-col gap-2 sm:hidden">
            {rows.map((row) => (
              <li key={row.id}>
                <Link
                  href={assetHref(row.id, query)}
                  data-testid="asset-card"
                  className="flex flex-col gap-1 rounded-xl border p-3 hover:bg-muted/50"
                >
                  <div className="flex items-start justify-between gap-2">
                    <span className="font-medium">{row.item}</span>
                    <WarrantyChip row={row} />
                  </div>
                  {brandModel(row) && (
                    <span className="text-xs text-muted-foreground">{brandModel(row)}</span>
                  )}
                  <span className="text-sm tabular-nums">{assetPrice(row)}</span>
                  <span className="text-xs text-muted-foreground">
                    {[row.merchant, formatInvoiceDate(row.date)].filter(Boolean).join(" · ")}
                    {row.warrantyEndsOn && ` · until ${formatInvoiceDate(row.warrantyEndsOn)}`}
                  </span>
                  {row.paidWith && (
                    <span className="text-xs text-muted-foreground" data-testid="asset-paid-with">
                      Paid with {row.paidWith}
                    </span>
                  )}
                </Link>
              </li>
            ))}
          </ul>

          {/* Laptops: a table. */}
          <div className="hidden overflow-x-auto rounded-xl border sm:block">
            <table className="w-full text-sm">
              <thead className="bg-muted/50 text-left">
                <tr>
                  <th scope="col" className="px-3 py-2 font-medium">
                    Item
                  </th>
                  <th scope="col" className="px-3 py-2 font-medium">
                    Merchant
                  </th>
                  <th scope="col" className="px-3 py-2 font-medium">
                    Date
                  </th>
                  <th scope="col" className="px-3 py-2 text-right font-medium">
                    Price
                  </th>
                  <th scope="col" className="px-3 py-2 font-medium">
                    Warranty
                  </th>
                  <th scope="col" className="px-3 py-2 font-medium">
                    Expires
                  </th>
                  <th scope="col" className="px-3 py-2 font-medium">
                    Source
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.id} data-testid="asset-row" className="border-t">
                    <td className="px-3 py-2">
                      <Link
                        href={assetHref(row.id, query)}
                        className="font-medium hover:underline"
                        data-testid="asset-link"
                      >
                        {row.item}
                      </Link>
                      {brandModel(row) && (
                        <div className="text-xs text-muted-foreground">{brandModel(row)}</div>
                      )}
                    </td>
                    <td className="px-3 py-2">
                      {row.merchant ?? "Unknown merchant"}
                      {row.paidWith && (
                        <div
                          className="text-xs text-muted-foreground"
                          data-testid="asset-paid-with"
                        >
                          Paid with {row.paidWith}
                        </div>
                      )}
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap">{formatInvoiceDate(row.date)}</td>
                    <td className="px-3 py-2 text-right whitespace-nowrap tabular-nums">
                      {assetPrice(row)}
                    </td>
                    <td className="px-3 py-2">
                      <WarrantyChip row={row} />
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap">
                      {row.warrantyEndsOn ? formatInvoiceDate(row.warrantyEndsOn) : "-"}
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap text-muted-foreground">
                      {sourceLabel(row.warrantySource)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p data-testid="asset-count" className="text-sm text-muted-foreground">
            {rows.length} item{rows.length === 1 ? "" : "s"}
          </p>
        </>
      )}
    </div>
  );
}
