"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Check, ChevronLeft, ChevronRight, Search, Trash2 } from "lucide-react";
import { cn } from "cn";

import { DisplayCurrencyBadge } from "@/components/invoices/display-currency-badge";
import { BehindChip } from "@/components/overview/behind-chip";
import { useOrigin } from "@/components/shell/back-link";
import { useDocParam, useRestoreOnReturn } from "@/components/shell/return-place";
import { useViewAs } from "@/components/shell/view-as";
import { Button } from "@/components/ui/button";
import { FilterFields } from "@/components/ui/filter-sheet";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { SortableHeader } from "@/components/ui/sortable-header";
import { StatusChip } from "@/components/upload/status-chip";
import { DocumentPanel } from "@/components/viewer/document-panel";
import { callApi } from "@/lib/api";
import { activeCount } from "@/lib/date-presets";
import { transactionsHref } from "@/lib/behind";
import { detailHref } from "@/lib/invoice-detail";
import { rememberList } from "@/lib/next-to-fix";
import { withFrom } from "@/lib/origin";
import { REVIEW_HREF } from "@/lib/review";
import {
  DEFAULT_FILTERS,
  allSelected,
  approvable,
  approvedNotice,
  bulkDeleteQuestion,
  categoryLabel,
  countLabel,
  deletedNotice,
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
  rowTitle,
  selectedRows,
  SORT_CHOICES,
  sortChoice,
  sourceLabel,
  statusChoices,
  toggled,
  UNKNOWN,
  withFilter,
  withSortChoice,
  withoutBehind,
  type InvoiceFacets,
  type InvoiceFilters,
  type InvoicePage,
  type InvoiceRow,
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
 *
 * Documents that stopped before an invoice was made are rows too (S-34.6); one opens the document
 * panel with its fixes. Rows can be ticked and deleted, or approved, together. Ticks belong to the
 * page shown: a new filter, sort or page starts with none.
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
  const [reloads, setReloads] = useState(0);
  const [ticks, setTicks] = useState<{ path: string; ids: Set<string> }>({
    path: listPath,
    ids: new Set(),
  });
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ text: string; error: boolean; path: string } | null>(null);
  // The open document panel lives in the URL, so coming back reopens it (S-34.10).
  const [openDocument, setOpenDocument] = useDocParam();
  const origin = useOrigin();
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
  }, [listPath, reloads]);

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
  useRestoreOnReturn(!loading && (page !== null || error !== null));
  const pages = pageCount(page?.total ?? 0);
  const needsReview = page?.needsReviewCount ?? 0;
  const viewAs = useViewAs(); // the review queue isn't open while viewing as a user (S-15.2)
  const canAct = !viewAs; // nothing is changed while viewing as a user (S-15.2)
  const rows = page?.items ?? [];
  const ticked = ticks.path === listPath ? ticks.ids : new Set<string>();
  const chosen = selectedRows(rows, ticked);
  const toApprove = approvable(chosen);

  function tick(next: Set<string>) {
    setTicks({ path: listPath, ids: next });
  }

  function reload() {
    setReloads((n) => n + 1);
  }

  async function deleteChosen() {
    if (chosen.length === 0 || !window.confirm(bulkDeleteQuestion(chosen.length))) return;
    setBusy(true);
    setNotice(null);
    const result = await callApi<{ deleted?: number; missing?: number }>(
      "POST",
      "/documents/delete",
      { ids: chosen.map((r) => r.documentId) },
    );
    setBusy(false);
    if (!result.ok) {
      setNotice({ text: result.message, error: true, path: listPath });
      return;
    }
    tick(new Set());
    setNotice({
      text: deletedNotice(result.data.deleted ?? 0, result.data.missing ?? 0),
      error: false,
      path: listPath,
    });
    reload();
  }

  async function approveChosen() {
    if (toApprove.length === 0) return;
    setBusy(true);
    setNotice(null);
    let approved = 0;
    let skipped = 0;
    let failed = 0;
    for (const row of toApprove) {
      const result = await callApi<unknown>(
        "POST",
        `/invoices/${encodeURIComponent(row.id)}/approve`,
      );
      if (result.ok) approved += 1;
      else if (result.status === 404 || result.status === 409) skipped += 1;
      else failed += 1;
    }
    setBusy(false);
    tick(new Set());
    setNotice({
      text: approvedNotice(approved, skipped, failed),
      error: failed > 0,
      path: listPath,
    });
    reload();
  }

  return (
    <div className="flex flex-col gap-section">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="page-title">Invoices</h1>
        {page && <DisplayCurrencyBadge currency={page.displayCurrency} />}
        {needsReview > 0 && viewAs && (
          <span
            data-testid="needs-review-badge"
            className="rounded-full bg-amber-100 px-2 py-1 label-text text-amber-800 dark:bg-amber-950 dark:text-amber-200"
          >
            {needsReview} need{needsReview === 1 ? "s" : ""} review
          </span>
        )}
        {needsReview > 0 && !viewAs && (
          <Link
            href={withFrom(REVIEW_HREF, origin)}
            data-testid="needs-review-badge"
            className="rounded-full bg-amber-100 px-2 py-1 label-text text-amber-800 hover:bg-amber-200 dark:bg-amber-950 dark:text-amber-200"
          >
            {needsReview} need{needsReview === 1 ? "s" : ""} review
          </Link>
        )}
      </div>

      <form
        role="search"
        className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4"
        onSubmit={(e) => {
          e.preventDefault();
          go(withFilter(filters, { q: search }));
        }}
      >
        <div className="col-span-2 flex flex-col gap-1 sm:col-span-3 lg:col-span-4">
          <Label htmlFor="invoice-search">Search</Label>
          <div className="relative">
            <Search
              className="pointer-events-none absolute top-1/2 left-2 size-4 -translate-y-1/2 text-muted-foreground"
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
        <FilterFields
          count={activeCount([
            filters.dateFrom || filters.dateTo,
            filters.merchantId,
            filters.country,
            filters.category,
            filters.status,
          ])}
        >
          {(p) => (
            <>
              <div className="flex flex-col gap-field">
                <Label htmlFor={`${p}invoice-from`}>From</Label>
                <Input
                  id={`${p}invoice-from`}
                  type="date"
                  value={filters.dateFrom}
                  onChange={(e) => go(withFilter(filters, { dateFrom: e.target.value }))}
                />
              </div>
              <div className="flex flex-col gap-field">
                <Label htmlFor={`${p}invoice-to`}>To</Label>
                <Input
                  id={`${p}invoice-to`}
                  type="date"
                  value={filters.dateTo}
                  onChange={(e) => go(withFilter(filters, { dateTo: e.target.value }))}
                />
              </div>
              <FilterSelect
                id={`${p}invoices-filter-merchant`}
                label="Merchant"
                value={filters.merchantId}
                onChange={(merchantId) => go(withFilter(filters, { merchantId }))}
                options={[
                  { value: UNKNOWN, label: "Unknown" },
                  ...(facets?.merchants ?? []).map((m) => ({ value: m.id, label: m.name })),
                ]}
              />
              <FilterSelect
                id={`${p}invoices-filter-country`}
                label="Country"
                value={filters.country}
                onChange={(country) => go(withFilter(filters, { country }))}
                options={[
                  { value: UNKNOWN, label: "Unknown" },
                  ...(facets?.countries ?? []).map((c) => ({ value: c, label: c })),
                ]}
              />
              <FilterSelect
                id={`${p}invoices-filter-category`}
                label="Category"
                value={filters.category}
                onChange={(category) => go(withFilter(filters, { category }))}
                options={(facets?.categories ?? []).map((c) => ({
                  value: c,
                  label: categoryLabel(c),
                }))}
              />
              <FilterSelect
                id={`${p}invoices-filter-status`}
                label="Status"
                value={filters.status}
                onChange={(status) => go(withFilter(filters, { status }))}
                options={statusChoices(!!viewAs).map((s) => ({
                  value: s,
                  label: invoiceStatusLabel(s),
                }))}
              />
              {/* Phones have no column headers to click, so they sort from here (S-35.7). */}
              <div className="flex flex-col gap-field sm:hidden">
                <Label htmlFor={`${p}invoice-sort`}>Sort</Label>
                <NativeSelect
                  id={`${p}invoice-sort`}
                  value={sortChoice(filters)}
                  onChange={(e) => go(withSortChoice(filters, e.target.value))}
                >
                  {sortChoice(filters) === "" && <option value="">Custom</option>}
                  {SORT_CHOICES.map((c) => (
                    <option key={c.value} value={c.value}>
                      {c.label}
                    </option>
                  ))}
                </NativeSelect>
              </div>
            </>
          )}
        </FilterFields>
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

      {filters.behind && (
        <BehindChip
          selector={filters.behind}
          name={page?.behindName ?? null}
          exclusions={filters}
          onClear={() => go(withoutBehind(filters))}
        >
          {!viewAs && page?.bankRows ? (
            <span className="text-muted-foreground" data-testid="behind-bank-rows">
              Also {page.bankRows} bank and card row{page.bankRows === 1 ? "" : "s"} ·{" "}
              <Link
                href={transactionsHref(filters.behind, filters)}
                className="font-semibold text-foreground underline-offset-4 hover:underline"
              >
                View in Transactions
              </Link>
            </span>
          ) : null}
        </BehindChip>
      )}

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      {canAct && rows.length > 0 && (
        <div className="flex items-center gap-2 rounded-md bg-muted/50 px-4 py-2">
          <p className="flex-1 text-sm" data-testid="selected-count">
            {chosen.length} selected
          </p>
          <Button
            variant="ghost"
            disabled={busy}
            onClick={() =>
              tick(allSelected(rows, ticked) ? new Set() : new Set(rows.map((r) => r.id)))
            }
          >
            {allSelected(rows, ticked) ? "Clear all" : "Select all"}
          </Button>
        </div>
      )}

      {notice && notice.path === listPath && (
        <p
          role={notice.error ? "alert" : "status"}
          className={cn(
            "rounded-md border px-4 py-2 text-sm",
            notice.error && "border-destructive/50 text-destructive",
          )}
          data-testid="invoice-notice"
        >
          {notice.text}
        </p>
      )}

      {rows.length === 0 && (page || !error) && (
        // Once, for phones and the table alike.
        <p
          className="rounded-xl border px-4 py-10 text-center text-sm text-muted-foreground surface-card"
          aria-busy={loading}
        >
          {!page
            ? "Loading…"
            : isFiltered(filters)
              ? "No invoices match these filters."
              : "No invoices yet. Upload a bill to get started."}
        </p>
      )}

      {/* Phones: one card per invoice, so the amount and status are never off screen (S-35.7). */}
      <ul
        className={cn(
          "flex flex-col divide-y rounded-xl border surface-card sm:hidden",
          rows.length === 0 && "hidden",
        )}
        aria-busy={loading}
        data-testid="invoice-cards"
      >
        {rows.map((row) => (
          <li
            key={row.id}
            data-testid="invoice-row"
            data-kind={row.kind}
            className={cn("flex items-start gap-4 p-4", ticked.has(row.id) && "bg-muted/40")}
          >
            {canAct && (
              <input
                type="checkbox"
                className="mt-1 size-4 shrink-0 accent-primary"
                checked={ticked.has(row.id)}
                disabled={busy}
                onChange={(e) => tick(toggled(ticked, row.id, e.target.checked))}
                aria-label={`Select ${rowTitle(row)}`}
                data-testid="row-select"
              />
            )}
            <div className="flex min-w-0 flex-1 flex-col gap-1">
              <div className="flex items-baseline justify-between gap-2">
                <RowTitle
                  row={row}
                  className="min-w-0 truncate"
                  onOpenDocument={setOpenDocument}
                  onOpenInvoice={() =>
                    rememberList(
                      window.sessionStorage,
                      origin,
                      rows.map((r) => r.id),
                    )
                  }
                  href={withFrom(detailHref(row.id, ""), origin)}
                />
                <span className="shrink-0 text-sm font-semibold whitespace-nowrap tabular-nums">
                  {formatTotal(row.grandTotal, row.currency, row.grandTotalAed, {
                    currency: page?.displayCurrency ?? "AED",
                    amount: row.grandTotalDisplay,
                  })}
                </span>
              </div>
              <div className="truncate text-xs text-muted-foreground">
                {[formatInvoiceDate(row.date), row.invoiceNo ?? row.labelNote]
                  .filter(Boolean)
                  .join(" · ")}
              </div>
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <StatusChip status={row.status} />
                {linkNote(row) && (
                  <span className="text-muted-foreground" data-testid="link-note">
                    {linkNote(row)}
                  </span>
                )}
              </div>
            </div>
          </li>
        ))}
      </ul>

      <div
        className={cn(
          "hidden overflow-x-auto rounded-xl border surface-card",
          rows.length > 0 && "sm:block",
        )}
      >
        <table className="w-full text-sm" aria-busy={loading}>
          <thead className="table-head bg-muted/50">
            <tr>
              {canAct && (
                <th scope="col" className="w-10 px-4 py-2">
                  <input
                    type="checkbox"
                    className="size-4 align-middle accent-primary"
                    checked={allSelected(rows, ticked)}
                    disabled={rows.length === 0 || busy}
                    onChange={(e) =>
                      tick(e.target.checked ? new Set(rows.map((r) => r.id)) : new Set())
                    }
                    aria-label="Select all on this page"
                    data-testid="select-page"
                  />
                </th>
              )}
              {COLUMNS.map((col) => (
                <SortableHeader
                  key={col.key}
                  label={col.label}
                  sortKey={col.key}
                  state={{ key: filters.sort, order: filters.order }}
                  onSort={(key) => go(nextSort(filters, key))}
                  numeric={col.numeric}
                  className="px-4 py-2"
                />
              ))}
            </tr>
          </thead>
          <tbody>
            {page?.items.map((row) => (
              <tr
                key={row.id}
                data-testid="invoice-row"
                data-kind={row.kind}
                className={cn("border-t", ticked.has(row.id) && "bg-muted/40")}
              >
                {canAct && (
                  <td className="w-10 px-4 py-2">
                    <input
                      type="checkbox"
                      className="size-4 align-middle accent-primary"
                      checked={ticked.has(row.id)}
                      disabled={busy}
                      onChange={(e) => tick(toggled(ticked, row.id, e.target.checked))}
                      aria-label={`Select ${rowTitle(row)}`}
                      data-testid="row-select"
                    />
                  </td>
                )}
                <td className="px-4 py-2 whitespace-nowrap text-muted-foreground">
                  {formatInvoiceDate(row.date)}
                </td>
                <td className="min-w-40 px-4 py-2 [overflow-wrap:anywhere]">
                  <RowTitle
                    row={row}
                    onOpenDocument={setOpenDocument}
                    onOpenInvoice={() =>
                      rememberList(
                        window.sessionStorage,
                        origin,
                        rows.map((r) => r.id),
                      )
                    }
                    href={withFrom(detailHref(row.id, ""), origin)}
                  />
                  {(row.invoiceNo ?? row.labelNote) && (
                    <div className="text-xs text-muted-foreground">
                      {row.invoiceNo ?? row.labelNote}
                    </div>
                  )}
                </td>
                <td className="px-4 py-2 text-muted-foreground">{row.country ?? "—"}</td>
                <td className="px-4 py-2 text-muted-foreground">
                  {row.kind === "document" ? "—" : categoryLabel(row.category)}
                </td>
                <td className="px-4 py-2 text-right font-semibold whitespace-nowrap tabular-nums">
                  {formatTotal(row.grandTotal, row.currency, row.grandTotalAed, {
                    currency: page?.displayCurrency ?? "AED",
                    amount: row.grandTotalDisplay,
                  })}
                </td>
                <td className="px-4 py-2">
                  <StatusChip status={row.status} />
                  {linkNote(row) && (
                    <div className="mt-1 text-xs text-muted-foreground" data-testid="link-note">
                      {linkNote(row)}
                    </div>
                  )}
                </td>
                <td className="px-4 py-2 text-muted-foreground">{sourceLabel(row.source)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {page && page.total > 0 && (
        <nav aria-label="Pages" className="flex items-center justify-between gap-2 text-sm">
          <span data-testid="invoice-count" className="text-muted-foreground">
            {countLabel(page.total, filters.status)}
          </span>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outline"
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
              disabled={filters.page >= pages}
              onClick={() => go({ ...filters, page: filters.page + 1 })}
            >
              Next
              <ChevronRight aria-hidden />
            </Button>
          </div>
        </nav>
      )}

      {/* Stays on screen while the rows scroll: above the phone's bottom navigation (3.5rem and
          the safe area), at the bottom of the window from md up. Only while rows are ticked. */}
      {canAct && chosen.length > 0 && (
        <div
          className="sticky bottom-[calc(3.5rem+env(safe-area-inset-bottom))] z-30 -mx-4 flex flex-wrap items-center gap-2 border-t surface-float px-4 py-2 md:bottom-0 md:mx-0 md:px-0"
          data-testid="invoice-actions"
        >
          <Button
            variant="outline"
            className="text-destructive"
            disabled={busy}
            onClick={() => void deleteChosen()}
          >
            <Trash2 aria-hidden />
            Delete {chosen.length} selected
          </Button>
          {toApprove.length > 0 && (
            <Button disabled={busy} onClick={() => void approveChosen()}>
              <Check aria-hidden />
              Approve {toApprove.length} as is
            </Button>
          )}
          {busy && <span className="text-sm text-muted-foreground">Working…</span>}
        </div>
      )}

      <DocumentPanel
        documentId={openDocument}
        onClose={() => setOpenDocument(null)}
        onChanged={reload}
        onOpenDocument={setOpenDocument}
      />
    </div>
  );
}

/** A row's name: opens the invoice, or the document panel for a stopped document (S-34.6). */
function RowTitle({
  row,
  href,
  className,
  onOpenDocument,
  onOpenInvoice,
}: {
  row: InvoiceRow;
  href: string;
  className?: string;
  onOpenDocument: (documentId: string) => void;
  onOpenInvoice: () => void;
}) {
  if (row.kind === "document") {
    return (
      <button
        type="button"
        onClick={() => onOpenDocument(row.documentId)}
        className={cn("text-left font-semibold hover:underline", className)}
        data-testid="document-link"
      >
        {rowTitle(row)}
      </button>
    );
  }
  return (
    <Link
      href={href}
      onClick={onOpenInvoice}
      className={cn("font-semibold hover:underline", className)}
      data-testid="invoice-link"
    >
      {rowTitle(row)}
    </Link>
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
    <div className="flex flex-col gap-field">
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
