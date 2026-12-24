"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, Search } from "lucide-react";
import { cn } from "cn";

import { DisplayCurrencyBadge } from "@/components/invoices/display-currency-badge";
import { useViewAs } from "@/components/shell/view-as";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { StatusChip } from "@/components/upload/status-chip";
import { callApi } from "@/lib/api";
import { detailHref } from "@/lib/invoice-detail";
import { REVIEW_HREF } from "@/lib/review";
import {
  DEFAULT_FILTERS,
  INVOICE_STATUSES,
  categoryLabel,
  filtersFromParams,
  filtersToParams,
  formatInvoiceDate,
  formatTotal,
  invoiceListPath,
  invoiceStatusLabel,
  isFiltered,
  nextSort,
  pageCount,
  linkNote,
  parseFacets,
  parseInvoicePage,
  sourceLabel,
  withFilter,
  type InvoiceFacets,
  type InvoiceFilters,
  type InvoicePage,
  type SortKey,
} from "@/lib/invoices";

const SEARCH_DELAY_MS = 300;

const COLUMNS: { key: SortKey; label: string; numeric?: boolean }[] = [
  { key: "date", label: "Date" },
  { key: "merchant", label: "Merchant" },
  { key: "country", label: "Country" },
  { key: "category", label: "Category" },
  { key: "total", label: "Total", numeric: true },
  { key: "status", label: "Status" },
  { key: "source", label: "Source" },
];

/**
 * The Invoices tab (S-8.1): a sortable, paged table with filters. Filters live in the URL, so a
 * filtered list survives a reload and can be bookmarked.
 */
export function InvoiceList() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const filters = filtersFromParams(new URLSearchParams(searchParams.toString()));
  const listPath = invoiceListPath(filters);

  const [page, setPage] = useState<InvoicePage | null>(null);
  const [facets, setFacets] = useState<InvoiceFacets | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadedPath, setLoadedPath] = useState<string | null>(null);
  const [search, setSearch] = useState(filters.q);
  // Only typing starts the search timer. Clear filters empties the box too, but its own change of
  // the URL lands a moment later: a timer started by it would put the old filters back.
  const typed = useRef(false);

  function go(next: InvoiceFilters) {
    const query = filtersToParams(next).toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  }

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", listPath).then((result) => {
      if (!live) return;
      setLoadedPath(listPath);
      if (result.ok) {
        setPage(parseInvoicePage(result.data));
        setError(null);
      } else {
        setError(result.message);
      }
    });
    return () => {
      live = false;
    };
  }, [listPath]);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", "/invoices/facets").then((result) => {
      if (live && result.ok) setFacets(parseFacets(result.data));
    });
    return () => {
      live = false;
    };
  }, []);

  // Typing in the search box updates the URL after a short pause. Any other change to the URL
  // (a filter, a sort, a page) restarts the wait, so the timer never applies stale filters.
  const urlQuery = searchParams.toString();
  useEffect(() => {
    if (!typed.current || search.trim() === filters.q.trim()) return;
    const timer = setTimeout(() => {
      typed.current = false;
      go(withFilter(filters, { q: search }));
    }, SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `filters` is rebuilt from `urlQuery`
  }, [search, urlQuery]);

  const loading = loadedPath !== listPath;
  const pages = pageCount(page?.total ?? 0);
  const needsReview = page?.needsReviewCount ?? 0;
  const viewAs = useViewAs(); // the review queue isn't open while viewing as a user (S-15.2)

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold">Invoices</h1>
        {page && <DisplayCurrencyBadge currency={page.displayCurrency} />}
        {needsReview > 0 && viewAs && (
          <span
            data-testid="needs-review-badge"
            className="rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-medium text-amber-800 dark:bg-amber-950 dark:text-amber-200"
          >
            {needsReview} need{needsReview === 1 ? "s" : ""} review
          </span>
        )}
        {needsReview > 0 && !viewAs && (
          <Link
            href={REVIEW_HREF}
            data-testid="needs-review-badge"
            className="rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-medium text-amber-800 hover:bg-amber-200 dark:bg-amber-950 dark:text-amber-200"
          >
            {needsReview} need{needsReview === 1 ? "s" : ""} review
          </Link>
        )}
      </div>

      <form
        role="search"
        className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4"
        onSubmit={(e) => {
          e.preventDefault();
          go(withFilter(filters, { q: search }));
        }}
      >
        <div className="col-span-2 flex flex-col gap-1 sm:col-span-3 lg:col-span-4">
          <Label htmlFor="invoice-search">Search</Label>
          <div className="relative">
            <Search
              className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground"
              aria-hidden
            />
            <Input
              id="invoice-search"
              type="search"
              className="pl-8"
              placeholder="Merchant, invoice or order number"
              value={search}
              onChange={(e) => {
                typed.current = true;
                setSearch(e.target.value);
              }}
            />
          </div>
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="invoice-from">From</Label>
          <Input
            id="invoice-from"
            type="date"
            value={filters.dateFrom}
            onChange={(e) => go(withFilter(filters, { dateFrom: e.target.value }))}
          />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="invoice-to">To</Label>
          <Input
            id="invoice-to"
            type="date"
            value={filters.dateTo}
            onChange={(e) => go(withFilter(filters, { dateTo: e.target.value }))}
          />
        </div>
        <FilterSelect
          id="invoice-merchant"
          label="Merchant"
          value={filters.merchantId}
          onChange={(merchantId) => go(withFilter(filters, { merchantId }))}
          options={(facets?.merchants ?? []).map((m) => ({ value: m.id, label: m.name }))}
        />
        <FilterSelect
          id="invoice-country"
          label="Country"
          value={filters.country}
          onChange={(country) => go(withFilter(filters, { country }))}
          options={(facets?.countries ?? []).map((c) => ({ value: c, label: c }))}
        />
        <FilterSelect
          id="invoice-category"
          label="Category"
          value={filters.category}
          onChange={(category) => go(withFilter(filters, { category }))}
          options={(facets?.categories ?? []).map((c) => ({ value: c, label: categoryLabel(c) }))}
        />
        <FilterSelect
          id="invoice-status"
          label="Status"
          value={filters.status}
          onChange={(status) => go(withFilter(filters, { status }))}
          options={INVOICE_STATUSES.map((s) => ({ value: s, label: invoiceStatusLabel(s) }))}
        />
        {isFiltered(filters) && (
          <div className="flex items-end">
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                typed.current = false;
                setSearch("");
                go({ ...DEFAULT_FILTERS, sort: filters.sort, order: filters.order });
              }}
            >
              Clear filters
            </Button>
          </div>
        )}
      </form>

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      <div className="overflow-x-auto rounded-xl border">
        <table className="w-full text-sm" aria-busy={loading}>
          <thead className="bg-muted/50 text-left">
            <tr>
              {COLUMNS.map((col) => {
                const active = filters.sort === col.key;
                const Arrow = filters.order === "asc" ? ArrowUp : ArrowDown;
                return (
                  <th
                    key={col.key}
                    scope="col"
                    aria-sort={
                      active ? (filters.order === "asc" ? "ascending" : "descending") : "none"
                    }
                    className={cn("px-3 py-2 font-medium", col.numeric && "text-right")}
                  >
                    <button
                      type="button"
                      onClick={() => go(nextSort(filters, col.key))}
                      className="inline-flex items-center gap-1 hover:underline"
                    >
                      {col.label}
                      {active && <Arrow className="size-3.5" aria-hidden />}
                    </button>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {page?.items.map((row) => (
              <tr key={row.id} data-testid="invoice-row" className="border-t">
                <td className="px-3 py-2 whitespace-nowrap">{formatInvoiceDate(row.date)}</td>
                <td className="px-3 py-2">
                  <Link
                    href={detailHref(row.id, searchParams.toString())}
                    className="font-medium hover:underline"
                    data-testid="invoice-link"
                  >
                    {row.merchant ?? "Unknown merchant"}
                  </Link>
                  {row.invoiceNo && (
                    <div className="text-xs text-muted-foreground">{row.invoiceNo}</div>
                  )}
                </td>
                <td className="px-3 py-2">{row.country ?? "—"}</td>
                <td className="px-3 py-2">{categoryLabel(row.category)}</td>
                <td className="px-3 py-2 text-right whitespace-nowrap tabular-nums">
                  {formatTotal(row.grandTotal, row.currency, row.grandTotalAed, {
                    currency: page?.displayCurrency ?? "AED",
                    amount: row.grandTotalDisplay,
                  })}
                </td>
                <td className="px-3 py-2">
                  <StatusChip status={row.status} />
                  {linkNote(row) && (
                    <div className="mt-1 text-xs text-muted-foreground" data-testid="link-note">
                      {linkNote(row)}
                    </div>
                  )}
                </td>
                <td className="px-3 py-2">{sourceLabel(row.source)}</td>
              </tr>
            ))}
            {page && page.items.length === 0 && (
              <tr>
                <td
                  colSpan={COLUMNS.length}
                  className="px-3 py-10 text-center text-muted-foreground"
                >
                  {isFiltered(filters)
                    ? "No invoices match these filters."
                    : "No invoices yet. Upload a bill to get started."}
                </td>
              </tr>
            )}
            {!page && !error && (
              <tr>
                <td
                  colSpan={COLUMNS.length}
                  className="px-3 py-10 text-center text-muted-foreground"
                >
                  Loading…
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {page && page.total > 0 && (
        <nav aria-label="Pages" className="flex items-center justify-between gap-3 text-sm">
          <span data-testid="invoice-count" className="text-muted-foreground">
            {page.total} invoice{page.total === 1 ? "" : "s"}
          </span>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={filters.page <= 1}
              onClick={() => go({ ...filters, page: filters.page - 1 })}
            >
              <ChevronLeft aria-hidden />
              Previous
            </Button>
            <span>
              Page {Math.min(filters.page, pages)} of {pages}
            </span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={filters.page >= pages}
              onClick={() => go({ ...filters, page: filters.page + 1 })}
            >
              Next
              <ChevronRight aria-hidden />
            </Button>
          </div>
        </nav>
      )}
    </div>
  );
}

function FilterSelect({
  id,
  label,
  value,
  onChange,
  options,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: { value: string; label: string }[];
}) {
  // Keep a value from the URL selectable even before the options load.
  const shown =
    value && !options.some((o) => o.value === value)
      ? [...options, { value, label: value }]
      : options;
  return (
    <div className="flex flex-col gap-1">
      <Label htmlFor={id}>{label}</Label>
      <NativeSelect id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">All</option>
        {shown.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </NativeSelect>
    </div>
  );
}
