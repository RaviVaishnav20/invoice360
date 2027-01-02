"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Search } from "lucide-react";
import { cn } from "cn";

import { useRestoreOnReturn } from "@/components/shell/return-place";
import { WarrantyChip } from "@/components/assets/warranty-chip";
import { Button } from "@/components/ui/button";
import { FilterFields } from "@/components/ui/filter-sheet";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { SortableHeader } from "@/components/ui/sortable-header";
import { callApi } from "@/lib/api";
import { activeCount } from "@/lib/date-presets";
import {
  ASSET_SORT,
  ASSET_SORT_KEYS,
  NO_ASSET_FILTERS,
  assetFacets,
  assetFiltersFromParams,
  assetPrice,
  assetFiltersToParams,
  assetHref,
  brandModel,
  filterAssets,
  hasAssetFilters,
  parseAssetList,
  sourceLabel,
  warrantyChip,
  type AssetFilters,
  type AssetList as List,
  type AssetSortKey,
  type WarrantyStatus,
} from "@/lib/assets";
import { formatInvoiceDate } from "@/lib/invoices";
import { sortRows } from "@/lib/sort";
import { useUrlSort } from "@/lib/use-url-sort";

const SEARCH_DELAY_MS = 300;

const COLUMNS: { key: AssetSortKey; label: string; numeric?: boolean }[] = [
  { key: "item", label: "Item" },
  { key: "merchant", label: "Merchant" },
  { key: "date", label: "Bought" },
  { key: "price", label: "Price", numeric: true },
  { key: "warranty", label: "Warranty" },
  { key: "expires", label: "Expires" },
  { key: "source", label: "Source" },
];

const STATUSES: WarrantyStatus[] = ["active", "expiring", "expired", "none"];

/**
 * The Assets and warranties tab (S-20.2): everything durable the user owns, with its warranty
 * status. Filters and the sort (S-34.13) live in the URL; every row is loaded, so both run here.
 */
export function AssetList() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const query = searchParams.toString();
  const filters = assetFiltersFromParams(new URLSearchParams(query));
  const [sort, sortBy] = useUrlSort(ASSET_SORT_KEYS);
  const [search, setSearch] = useState(filters.q);
  // Only typing starts the search timer; Clear filters empties the box without one.
  const typed = useRef(false);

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

  // The filters as last asked for. The URL catches up a moment after `go`, so two quick changes
  // (leaving one price box and pressing Enter in the other) build on each other, not on the
  // filters of the last render.
  const latest = useRef(filters);
  useEffect(() => {
    latest.current = assetFiltersFromParams(new URLSearchParams(query));
  }, [query]);

  function go(change: Partial<AssetFilters>) {
    const next = { ...latest.current, ...change };
    latest.current = next;
    const q = assetFiltersToParams(next, new URLSearchParams(query)).toString();
    router.replace(q ? `${pathname}?${q}` : pathname, { scroll: false });
  }

  // Typing in the search box updates the URL after a short pause; any other change to the URL
  // restarts the wait, so the timer never puts back stale filters.
  useEffect(() => {
    if (!typed.current || search.trim() === filters.q.trim()) return;
    const timer = setTimeout(() => {
      typed.current = false;
      go({ q: search });
    }, SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `filters` is rebuilt from `query`
  }, [search, query]);

  const rows = data ? sortRows(filterAssets(data.items, filters), ASSET_SORT, sort) : [];
  const facets = data ? assetFacets(data.items) : { categories: [], shops: [] };
  const hidden = data ? data.items.filter((r) => r.status !== "owned").length : 0;

  return (
    <div className="flex flex-col gap-section">
      <h1 className="page-title">Assets and warranties</h1>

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
                onClick={() => go({ warranty: active ? "" : status })}
                className={cn(
                  "inline-flex h-10 items-center gap-1 rounded-full border px-4 text-sm transition-colors md:h-8",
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
                onChange={(e) => go({ view: e.target.checked ? "all" : "owned" })}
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

      {data && data.items.length > 0 && (
        <form
          role="search"
          className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-6"
          onSubmit={(e) => {
            e.preventDefault();
            typed.current = false;
            go({ q: search });
          }}
        >
          <div className="col-span-2 flex flex-col gap-1 sm:col-span-3 lg:col-span-6">
            <Label htmlFor="asset-search">Search</Label>
            <div className="relative">
              <Search
                className="pointer-events-none absolute top-1/2 left-2 size-4 -translate-y-1/2 text-muted-foreground"
                aria-hidden
              />
              <Input
                id="asset-search"
                type="search"
                className="pl-8"
                placeholder="Name, brand or model"
                value={search}
                onChange={(e) => {
                  typed.current = true;
                  setSearch(e.target.value);
                }}
              />
            </div>
          </div>
          <FilterFields
            count={activeCount([
              filters.category,
              filters.shop,
              filters.boughtFrom || filters.boughtTo,
              filters.priceMin || filters.priceMax,
            ])}
          >
            {(p) => (
              <>
                <Choice
                  id={`${p}asset-category`}
                  label="Category"
                  value={filters.category}
                  options={facets.categories}
                  onChange={(category) => go({ category })}
                />
                <Choice
                  id={`${p}asset-shop`}
                  label="Shop"
                  value={filters.shop}
                  options={facets.shops}
                  onChange={(shop) => go({ shop })}
                />
                <div className="flex flex-col gap-field">
                  <Label htmlFor={`${p}asset-from`}>Bought from</Label>
                  <Input
                    id={`${p}asset-from`}
                    type="date"
                    value={filters.boughtFrom}
                    max={filters.boughtTo || undefined}
                    onChange={(e) => go({ boughtFrom: e.target.value })}
                  />
                </div>
                <div className="flex flex-col gap-field">
                  <Label htmlFor={`${p}asset-to`}>Bought to</Label>
                  <Input
                    id={`${p}asset-to`}
                    type="date"
                    value={filters.boughtTo}
                    min={filters.boughtFrom || undefined}
                    onChange={(e) => go({ boughtTo: e.target.value })}
                  />
                </div>
                <Amount
                  id={`${p}asset-min`}
                  label="Price from (AED)"
                  value={filters.priceMin}
                  onChange={(priceMin) => go({ priceMin })}
                />
                <Amount
                  id={`${p}asset-max`}
                  label="Price to (AED)"
                  value={filters.priceMax}
                  onChange={(priceMax) => go({ priceMax })}
                />
              </>
            )}
          </FilterFields>
          {(hasAssetFilters(filters) || filters.warranty) && (
            <div className="flex items-end">
              <Button
                type="button"
                variant="ghost"
                onClick={() => {
                  typed.current = false;
                  setSearch("");
                  go({ ...NO_ASSET_FILTERS, view: filters.view });
                }}
              >
                Clear filters
              </Button>
            </div>
          )}
        </form>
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
            : "No items match these filters."}
        </div>
      )}

      {rows.length > 0 && (
        <>
          {/* Phones: one card per item. */}
          <ul className="flex flex-col gap-row sm:hidden">
            {rows.map((row) => (
              <li key={row.id}>
                <Link
                  href={assetHref(row.id, query)}
                  data-testid="asset-card"
                  className="flex flex-col gap-1 rounded-xl border surface-card p-4 hover:bg-muted/50"
                >
                  <div className="flex items-start justify-between gap-2">
                    <span className="font-semibold">{row.item}</span>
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
          <div className="hidden overflow-x-auto rounded-xl border surface-card sm:block">
            <table className="w-full text-sm">
              <thead className="table-head bg-muted/50">
                <tr>
                  {COLUMNS.map((col) => (
                    <SortableHeader
                      key={col.key}
                      label={col.label}
                      sortKey={col.key}
                      state={sort}
                      onSort={sortBy}
                      numeric={col.numeric}
                      className="px-4 py-2"
                    />
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.id} data-testid="asset-row" className="border-t">
                    <td className="px-4 py-2">
                      <Link
                        href={assetHref(row.id, query)}
                        className="font-semibold hover:underline"
                        data-testid="asset-link"
                      >
                        {row.item}
                      </Link>
                      {brandModel(row) && (
                        <div className="text-xs text-muted-foreground">{brandModel(row)}</div>
                      )}
                    </td>
                    <td className="px-4 py-2">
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
                    <td className="px-4 py-2 whitespace-nowrap">{formatInvoiceDate(row.date)}</td>
                    <td className="px-4 py-2 text-right whitespace-nowrap tabular-nums">
                      {assetPrice(row)}
                    </td>
                    <td className="px-4 py-2">
                      <WarrantyChip row={row} />
                    </td>
                    <td className="px-4 py-2 whitespace-nowrap">
                      {row.warrantyEndsOn ? formatInvoiceDate(row.warrantyEndsOn) : "-"}
                    </td>
                    <td className="px-4 py-2 whitespace-nowrap text-muted-foreground">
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

function Choice({
  id,
  label,
  value,
  options,
  onChange,
}: {
  id: string;
  label: string;
  value: string;
  options: string[];
  onChange: (value: string) => void;
}) {
  return (
    <div className="flex flex-col gap-field">
      <Label htmlFor={id}>{label}</Label>
      <NativeSelect id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">All</option>
        {/* A value from the URL that no item has any more stays pickable, so it can be cleared. */}
        {value && !options.includes(value) && <option value={value}>{value}</option>}
        {options.map((option) => (
          <option key={option} value={option}>
            {option}
          </option>
        ))}
      </NativeSelect>
    </div>
  );
}

/** A price bound in AED. The URL changes when the box is left or Enter is pressed, not on every
 * key, so a half-typed number never filters the list. */
function Amount({
  id,
  label,
  value,
  onChange,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  const [draft, setDraft] = useState(value);
  const [shown, setShown] = useState(value);
  if (shown !== value) {
    // The URL changed (Clear filters, Back): show its value.
    setShown(value);
    setDraft(value);
  }
  const commit = () => {
    const clean = draft.trim();
    if (clean !== value) onChange(clean);
  };
  return (
    <div className="flex flex-col gap-field">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        type="number"
        inputMode="decimal"
        min={0}
        step="0.01"
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            commit();
          }
        }}
      />
    </div>
  );
}
