"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ChevronLeft, ChevronRight, Search, X } from "lucide-react";
import { cn } from "cn";

import { useRestoreOnReturn } from "@/components/shell/return-place";
import { BehindChip } from "@/components/overview/behind-chip";
import { Button } from "@/components/ui/button";
import { FilterFields } from "@/components/ui/filter-sheet";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { SortableHeader } from "@/components/ui/sortable-header";
import { ACCOUNTS_PATH, accountName, parseAccounts, type Account } from "@/lib/accounts";
import { callApi } from "@/lib/api";
import { activeCount } from "@/lib/date-presets";
import { buildTree, flatten, parseCategories, type CategoryNode } from "@/lib/categories";
import { formatInvoiceDate } from "@/lib/invoices";
import {
  DEFAULT_FILTERS,
  MATCHES,
  MATCH_LABELS,
  SPEND_STATUSES,
  SPEND_STATUS_LABELS,
  detailHref,
  filtersFromParams,
  filtersToParams,
  formatAmount,
  isFiltered,
  listPath,
  pageCount,
  parseTxnPage,
  rowName,
  statusLabel,
  typeLabel,
  withFilter,
  withSort,
  withoutBehind,
  WAITINGS,
  WAITING_LABELS,
  type Waiting,
  type Match,
  type TxnFilters,
  type TxnPage,
  type TxnSortKey,
} from "@/lib/transactions";

const SEARCH_DELAY_MS = 300;
const COLUMNS: { key: TxnSortKey; label: string; numeric?: boolean }[] = [
  { key: "date", label: "Date" },
  { key: "merchant", label: "Merchant" },
  { key: "account", label: "Account" },
  { key: "type", label: "What it is" },
  { key: "category", label: "Category" },
  { key: "amount", label: "Amount", numeric: true },
  { key: "invoice", label: "Invoice" },
];

const MATCH_STYLES: Record<Match, string> = {
  linked: "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200",
  suggested: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200",
  statement_only: "bg-muted text-muted-foreground",
  excluded: "bg-muted text-muted-foreground",
};

export function MatchChip({ match }: { match: Match | null }) {
  if (!match) return <span className="text-muted-foreground">—</span>;
  return (
    <span
      data-testid="match-chip"
      className={cn(
        "inline-block rounded-full px-2 py-1 label-text whitespace-nowrap",
        MATCH_STYLES[match],
      )}
    >
      {MATCH_LABELS[match]}
    </span>
  );
}

/**
 * The transactions list (S-29.3): every statement row, filtered by account, date, category, how
 * it counts and whether an invoice explains it. Filters live in the URL.
 */
export function TransactionList() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const urlQuery = searchParams.toString();
  const filters = filtersFromParams(new URLSearchParams(urlQuery));
  const path = listPath(filters);

  const [page, setPage] = useState<TxnPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadedPath, setLoadedPath] = useState<string | null>(null);
  const [search, setSearch] = useState(filters.q);
  // Only typing starts the search timer. Clear filters empties the box too, but its own change of
  // the URL lands a moment later: a timer started by it would put the old filters back.
  const typed = useRef(false);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [categories, setCategories] = useState<CategoryNode[]>([]);

  function go(next: TxnFilters) {
    const query = filtersToParams(next).toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  }

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", path).then((result) => {
      if (!live) return;
      setLoadedPath(path);
      if (result.ok) {
        setPage(parseTxnPage(result.data));
        setError(null);
      } else {
        setError(result.message);
      }
    });
    return () => {
      live = false;
    };
  }, [path]);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", ACCOUNTS_PATH).then((result) => {
      if (live && result.ok) setAccounts(parseAccounts(result.data));
    });
    void callApi<unknown>("GET", "/categories").then((result) => {
      if (live && result.ok) setCategories(flatten(buildTree(parseCategories(result.data))));
    });
    return () => {
      live = false;
    };
  }, []);

  // Typing in the search box updates the URL after a short pause.
  useEffect(() => {
    if (!typed.current || search.trim() === filters.q.trim()) return;
    const timer = setTimeout(() => {
      typed.current = false;
      go(withFilter(filters, { q: search }));
    }, SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `filters` is rebuilt from `urlQuery`
  }, [search, urlQuery]);

  const loading = loadedPath !== path;
  // Coming back from a detail page opens the list where it was left (S-34.10).
  useRestoreOnReturn(!loading && (page !== null || error !== null));
  const pages = pageCount(page?.total ?? 0);

  return (
    <div className="flex flex-col gap-section">
      <div className="flex flex-col gap-1">
        <Link
          href="/accounts"
          className="inline-flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
        >
          <ChevronLeft className="size-4" aria-hidden />
          Accounts
        </Link>
        <h1 className="page-title">Transactions</h1>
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
          <Label htmlFor="txn-search">Search</Label>
          <div className="relative">
            <Search
              className="pointer-events-none absolute top-1/2 left-2 size-4 -translate-y-1/2 text-muted-foreground"
              aria-hidden
            />
            <Input
              id="txn-search"
              type="search"
              className="pl-8"
              placeholder="Merchant, description or amount"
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
            filters.accountId,
            filters.dateFrom || filters.dateTo,
            filters.categoryId,
            filters.spendStatus,
            filters.match,
          ])}
        >
          {(p) => (
            <>
              <FilterSelect
                id={`${p}txn-account`}
                label="Account"
                value={filters.accountId}
                onChange={(accountId) => go(withFilter(filters, { accountId }))}
                options={accounts.map((a) => ({ value: a.id, label: accountName(a) }))}
              />
              <div className="flex flex-col gap-field">
                <Label htmlFor={`${p}txn-from`}>From</Label>
                <Input
                  id={`${p}txn-from`}
                  type="date"
                  value={filters.dateFrom}
                  onChange={(e) => go(withFilter(filters, { dateFrom: e.target.value }))}
                />
              </div>
              <div className="flex flex-col gap-field">
                <Label htmlFor={`${p}txn-to`}>To</Label>
                <Input
                  id={`${p}txn-to`}
                  type="date"
                  value={filters.dateTo}
                  onChange={(e) => go(withFilter(filters, { dateTo: e.target.value }))}
                />
              </div>
              <FilterSelect
                id={`${p}txn-category`}
                label="Category"
                value={filters.categoryId}
                onChange={(categoryId) => go(withFilter(filters, { categoryId }))}
                options={categories.map((c) => ({
                  value: c.id,
                  label: `${"\u00a0\u00a0".repeat(c.depth)}${c.name}`,
                }))}
              />
              <FilterSelect
                id={`${p}txn-status`}
                label="Counts as"
                value={filters.spendStatus}
                onChange={(spendStatus) => go(withFilter(filters, { spendStatus }))}
                options={SPEND_STATUSES.map((s) => ({ value: s, label: SPEND_STATUS_LABELS[s] }))}
              />
              <FilterSelect
                id={`${p}txn-match`}
                label="Invoice"
                value={filters.match}
                onChange={(match) => go(withFilter(filters, { match }))}
                options={MATCHES.map((m) => ({ value: m, label: MATCH_LABELS[m] }))}
              />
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
                go({ ...DEFAULT_FILTERS, sort: filters.sort });
              }}
            >
              Clear filters
            </Button>
          </div>
        )}
      </form>

      {(WAITINGS as readonly string[]).includes(filters.waiting) && (
        <span
          className="inline-flex w-fit items-center gap-1 rounded-full bg-primary/10 py-1 pr-1 pl-2 label-text text-primary"
          data-testid="waiting-chip"
        >
          {WAITING_LABELS[filters.waiting as Waiting]}
          <button
            type="button"
            onClick={() => go(withFilter(filters, { waiting: "" }))}
            className="flex size-5 items-center justify-center rounded-full hover:bg-primary/15"
            aria-label={`Clear ${WAITING_LABELS[filters.waiting as Waiting]}`}
          >
            <X className="size-4" aria-hidden />
          </button>
        </span>
      )}

      {filters.behind && (
        <BehindChip
          selector={filters.behind}
          name={page?.behindName ?? null}
          exclusions={filters}
          onClear={() => go(withoutBehind(filters))}
        />
      )}

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      {/* Phones: one card per transaction, so the amount is never off screen. */}
      <ul
        className="flex flex-col divide-y rounded-xl border surface-card sm:hidden"
        aria-busy={loading}
      >
        {page?.items.map((row) => (
          <li key={row.id} data-testid="txn-row" className="relative flex flex-col gap-1 p-4">
            <div className="flex items-baseline justify-between gap-2">
              <Link
                href={detailHref(row.id, urlQuery)}
                className="min-w-0 truncate font-semibold after:absolute after:inset-0"
                data-testid="txn-link"
              >
                {rowName(row)}
              </Link>
              <span
                className={cn(
                  "shrink-0 text-sm whitespace-nowrap tabular-nums",
                  row.direction === "credit" && "text-emerald-700 dark:text-emerald-400",
                )}
              >
                {formatAmount(row)}
              </span>
            </div>
            <div className="truncate text-xs text-muted-foreground">
              {[formatInvoiceDate(row.date), row.account].filter(Boolean).join(" · ")}
            </div>
            <div className="flex items-center justify-between gap-2 text-xs">
              <span className="min-w-0 truncate">
                {typeLabel(row.txnType)}
                {row.category ? ` · ${row.category}` : ""}
                <span className="text-muted-foreground"> · {statusLabel(row)}</span>
              </span>
              <MatchChip match={row.match} />
            </div>
          </li>
        ))}
        {page && page.items.length === 0 && (
          <li className="px-4 py-10 text-center text-sm text-muted-foreground">
            {isFiltered(filters)
              ? "No transactions match these filters."
              : "No transactions yet. Upload a bank or card statement to see them here."}
          </li>
        )}
        {!page && !error && (
          <li className="px-4 py-10 text-center text-sm text-muted-foreground">Loading…</li>
        )}
      </ul>

      <div className="hidden overflow-x-auto rounded-xl border surface-card sm:block">
        <table className="w-full text-sm" aria-busy={loading}>
          <thead className="table-head bg-muted/50">
            <tr>
              {COLUMNS.map((col) => (
                <SortableHeader
                  key={col.key}
                  label={col.label}
                  sortKey={col.key}
                  state={filters.sort}
                  onSort={(key) => go(withSort(filters, key))}
                  numeric={col.numeric}
                  className="px-4 py-2"
                />
              ))}
            </tr>
          </thead>
          <tbody>
            {page?.items.map((row) => (
              <tr key={row.id} data-testid="txn-row" className="border-t">
                <td className="px-4 py-2 whitespace-nowrap text-muted-foreground">
                  {formatInvoiceDate(row.date)}
                </td>
                <td className="max-w-64 px-4 py-2">
                  <Link
                    href={detailHref(row.id, urlQuery)}
                    className="block truncate font-semibold hover:underline"
                    data-testid="txn-link"
                  >
                    {rowName(row)}
                  </Link>
                  {row.merchant && row.description && (
                    <div className="truncate text-xs text-muted-foreground">{row.description}</div>
                  )}
                </td>
                <td className="px-4 py-2 whitespace-nowrap text-muted-foreground">
                  {row.account ?? "—"}
                </td>
                <td className="px-4 py-2">
                  <div>{typeLabel(row.txnType)}</div>
                  <div className="text-xs text-muted-foreground">{statusLabel(row)}</div>
                </td>
                <td className="px-4 py-2 text-muted-foreground">{row.category ?? "—"}</td>
                <td
                  className={cn(
                    "px-4 py-2 text-right whitespace-nowrap tabular-nums",
                    row.direction === "credit" && "text-emerald-700 dark:text-emerald-400",
                  )}
                >
                  {formatAmount(row)}
                </td>
                <td className="px-4 py-2">
                  <MatchChip match={row.match} />
                </td>
              </tr>
            ))}
            {page && page.items.length === 0 && (
              <tr>
                <td
                  colSpan={COLUMNS.length}
                  className="px-4 py-10 text-center text-muted-foreground"
                >
                  {isFiltered(filters)
                    ? "No transactions match these filters."
                    : "No transactions yet. Upload a bank or card statement to see them here."}
                </td>
              </tr>
            )}
            {!page && !error && (
              <tr>
                <td
                  colSpan={COLUMNS.length}
                  className="px-4 py-10 text-center text-muted-foreground"
                >
                  Loading…
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {page && page.total > 0 && (
        <nav aria-label="Pages" className="flex items-center justify-between gap-2 text-sm">
          <span data-testid="txn-count" className="whitespace-nowrap text-muted-foreground">
            {page.total} transaction{page.total === 1 ? "" : "s"}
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
            <span className="whitespace-nowrap">
              <span className="hidden sm:inline">Page </span>
              {Math.min(filters.page, pages)} of {pages}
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
      ? [...options, { value, label: "…" }]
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
