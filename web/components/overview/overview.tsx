"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ChevronRight } from "lucide-react";
import { cn } from "cn";

import { useRestoreOnReturn } from "@/components/shell/return-place";
import { FromLink } from "@/components/shell/back-link";
import { DisplayCurrencyBadge } from "@/components/invoices/display-currency-badge";
import { useViewAs } from "@/components/shell/view-as";
import { OverviewFilterBar } from "@/components/overview/overview-filters";
import { NumberCard, Panel } from "@/components/overview/panels";
import { SpendTrend } from "@/components/overview/spend-trend";
import { Button } from "@/components/ui/button";
import { DatePresets } from "@/components/ui/date-presets";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { paidFromPath, parsePaidFrom, type PaidFromSlice } from "@/lib/accounts-summary";
import { callApi } from "@/lib/api";
import {
  accountSelector,
  behindHref,
  categorySelector,
  countrySelector,
  fixLabel,
  merchantSelector,
  type BehindContext,
  type RowCounts,
} from "@/lib/behind";
import { activeCount } from "@/lib/date-presets";
import { detailHref } from "@/lib/invoice-detail";
import { DUPLICATES_HREF, formatInvoiceDate, formatTotal } from "@/lib/invoices";
import {
  DEFAULT_OVERVIEW_FILTERS,
  categoryKey,
  categoryName,
  countryLabel,
  merchantLabel,
  overviewFiltersFromParams,
  overviewFiltersToParams,
  overviewOptionsPath,
  overviewPath,
  parseOverview,
  parseOverviewOptions,
  shownAmount,
  trendTitle,
  type Amount,
  type Overview as OverviewData,
  type OverviewFilters,
  type OverviewOptions,
} from "@/lib/overview";
import { COUNTRIES } from "@/lib/profile";
import { REVIEW_HREF } from "@/lib/review";
import { CARD_PAYMENTS_HREF, DOUBLE_COUNTS_HREF, UNTYPED_HREF } from "@/lib/transactions";

/**
 * The Overview tab (S-14.2): where the money goes. Filters (date range, country, and what to
 * leave out, S-34.4) and the category being drilled into live in the URL. Every sum is worked out
 * by the API; the page only shows it.
 */
export function Overview() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const filters = overviewFiltersFromParams(new URLSearchParams(searchParams.toString()));
  const path = overviewPath(filters);
  const optionsPath = overviewOptionsPath(filters);

  const [data, setData] = useState<OverviewData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadedPath, setLoadedPath] = useState<string | null>(null);

  function go(next: OverviewFilters) {
    const query = overviewFiltersToParams(next).toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  }

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", path).then((result) => {
      if (!live) return;
      setLoadedPath(path);
      if (result.ok) {
        setData(parseOverview(result.data));
        setError(null);
      } else {
        setError(result.message);
      }
    });
    return () => {
      live = false;
    };
  }, [path]);

  const [options, setOptions] = useState<OverviewOptions | null>(null);
  const [optionsFailed, setOptionsFailed] = useState(false);
  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", optionsPath).then((result) => {
      if (!live) return;
      setOptionsFailed(!result.ok);
      if (result.ok) setOptions(parseOverviewOptions(result.data));
    });
    return () => {
      live = false;
    };
  }, [optionsPath]);

  const viewing = useViewAs() !== null;
  const loading = loadedPath !== path;
  // Coming back from a detail page opens the list where it was left (S-34.10).
  useRestoreOnReturn(!loading && (data !== null || error !== null));
  const currency = data?.displayCurrency ?? "AED";
  // What every row's link keeps (S-34.9): the range as the API answered it, so the default
  // last 12 months stays the same range on the other tab.
  const context: BehindContext = {
    ...filters,
    dateFrom: data?.dateFrom ?? filters.dateFrom,
    dateTo: data?.dateTo ?? filters.dateTo,
  };
  const link = (selector: string, counts: RowCounts) => ({
    href: behindHref(selector, counts, context, viewing),
    note: fixLabel(selector, counts, viewing),
  });
  const rangeProps = {
    filters,
    shown: { dateFrom: data?.dateFrom ?? "", dateTo: data?.dateTo ?? "" },
    onChange: (next: Partial<OverviewFilters>) => go({ ...filters, ...next }),
  };

  return (
    <div className="flex flex-col gap-section" aria-busy={loading}>
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="page-title">Overview</h1>
        {data && <DisplayCurrencyBadge currency={data.displayCurrency} />}
        {data && <AlertChips alerts={data.alerts} />}
      </div>

      {/* The range: in line from the sm width up; on a phone it is in the Filters panel (S-35.8). */}
      <form
        className="hidden gap-4 sm:flex sm:flex-col"
        onSubmit={(e) => e.preventDefault()}
        aria-label="Filters"
      >
        <RangeFields idPrefix="" {...rangeProps} />
      </form>

      <OverviewFilterBar
        filters={filters}
        options={options}
        optionsFailed={optionsFailed}
        currency={currency}
        viewing={viewing}
        onChange={(next) => go({ ...filters, ...next })}
        rangeCount={activeCount([filters.dateFrom || filters.dateTo, filters.country])}
        range={<RangeFields idPrefix="sheet-" {...rangeProps} />}
      />

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      {!data && !error && <OverviewPlaceholder />}

      {data && (
        <>
          {/* The range doesn't change these two; it changes everything under "In the range". */}
          <section className="flex flex-col gap-2" data-testid="group-now">
            <h2 className="section-title">Right now</h2>
            <div className="grid gap-4 sm:grid-cols-2">
              <NumberCard label="This month" value={data.cards.thisMonth} currency={currency} />
              <NumberCard label="Year to date" value={data.cards.yearToDate} currency={currency} />
            </div>
          </section>

          <section className="flex flex-col gap-2" data-testid="group-range">
            <h2 className="section-title">
              In the range
              <span className="ml-2 text-sm font-normal text-muted-foreground">
                {formatInvoiceDate(data.dateFrom)} – {formatInvoiceDate(data.dateTo)}
              </span>
            </h2>
            <div className="grid gap-4 sm:grid-cols-2">
              <NumberCard
                label="Spent"
                value={data.cards.inRange}
                currency={currency}
                testId="card-range"
              />
              <div className="rounded-xl border surface-card p-4" data-testid="card-count">
                <p className="text-xs text-muted-foreground">Purchases</p>
                <p className="mt-1 figure">{data.cards.purchaseCount}</p>
              </div>
            </div>
          </section>

          <Panel title={trendTitle(data.trend)} testId="trend">
            <SpendTrend trend={data.trend} currency={currency} />
          </Panel>

          <div className="grid gap-4 lg:grid-cols-2">
            <Panel
              title={
                data.categories.parent ? (
                  <span className="flex items-center gap-1">
                    <button
                      type="button"
                      className="underline-offset-4 hover:underline"
                      onClick={() => go({ ...filters, categoryId: "" })}
                    >
                      Categories
                    </button>
                    <ChevronRight className="size-4" aria-hidden />
                    {data.categories.parent.name}
                  </span>
                ) : (
                  "Categories"
                )
              }
              testId="categories"
            >
              <BarList
                currency={currency}
                rows={data.categories.items.map((item) => ({
                  key: categoryKey(item),
                  label: categoryName(item.name, item.cashUnaccounted),
                  amount: item.amount,
                  ...link(categorySelector(item, data.categories.parent?.id ?? null), item),
                  onDrill:
                    item.hasChildren && item.id
                      ? () => go({ ...filters, categoryId: item.id as string })
                      : undefined,
                }))}
              />
            </Panel>
            <Panel title="Top merchants" testId="merchants">
              <BarList
                currency={currency}
                rows={data.merchants.map((m) => ({
                  key: m.id ?? `name:${m.name ?? "unknown"}`,
                  label: merchantLabel(m.name, m.country, data.merchants),
                  amount: m.amount,
                  ...link(merchantSelector(m), m),
                }))}
              />
            </Panel>
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <Panel title="By country" testId="countries">
              <BarList
                currency={currency}
                rows={data.countries.map((c) => ({
                  key: c.country ?? "unknown",
                  label: countryLabel(c.country),
                  amount: c.amount,
                  ...link(countrySelector(c.country), c),
                }))}
              />
            </Panel>
            {!viewing && <PaidFromPanel filters={filters} currency={currency} context={context} />}
            <Panel
              title="Recent purchases"
              testId="recent"
              className={viewing ? undefined : "lg:col-span-2"}
            >
              {data.recent.length === 0 ? (
                <Empty />
              ) : (
                <ul className="divide-y text-sm">
                  {data.recent.map((r) => {
                    const content = (
                      <>
                        <span className="min-w-0">
                          <span className="block truncate font-semibold">
                            {r.merchant ?? "Unknown merchant"}
                          </span>
                          <span className="text-xs text-muted-foreground">
                            {formatInvoiceDate(r.date)}
                            {r.invoiceId ? "" : " · From a statement"}
                          </span>
                        </span>
                        <span className="shrink-0 text-right tabular-nums">
                          {formatTotal(r.grandTotal, r.currency, r.grandTotalAed, {
                            currency,
                            amount: r.grandTotalDisplay,
                          })}
                        </span>
                      </>
                    );
                    const row = "flex items-center justify-between gap-2 py-2";
                    return (
                      <li key={`${r.kind}:${r.id}`}>
                        {r.invoiceId ? (
                          <FromLink
                            href={detailHref(r.invoiceId, "")}
                            className={`${row} hover:bg-muted/50`}
                          >
                            {content}
                          </FromLink>
                        ) : (
                          <div className={row}>{content}</div>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </Panel>
          </div>
        </>
      )}
    </div>
  );
}

const ALERT_CHIP =
  "rounded-full bg-amber-100 px-2 py-1 label-text text-amber-800 dark:bg-amber-950 dark:text-amber-200";

/** An alert that links to where it's dealt with; plain text while viewing as a user (S-15.2),
 * when the review queue and Upload aren't open. */
function AlertChip({
  href,
  testId,
  children,
}: {
  href: string;
  testId: string;
  children: ReactNode;
}) {
  const viewing = useViewAs() !== null;
  if (viewing) {
    return (
      <span className={ALERT_CHIP} data-testid={testId}>
        {children}
      </span>
    );
  }
  return (
    <Link href={href} className={cn(ALERT_CHIP, "hover:bg-amber-200")} data-testid={testId}>
      {children}
    </Link>
  );
}

function AlertChips({ alerts }: { alerts: OverviewData["alerts"] }) {
  return (
    <>
      {alerts.needsReview > 0 && (
        <AlertChip href={REVIEW_HREF} testId="alert-review">
          {alerts.needsReview} need{alerts.needsReview === 1 ? "s" : ""} review
        </AlertChip>
      )}
      {alerts.possibleDuplicates > 0 && (
        <AlertChip href={DUPLICATES_HREF} testId="alert-duplicates">
          {alerts.possibleDuplicates} possible duplicate{alerts.possibleDuplicates === 1 ? "" : "s"}
        </AlertChip>
      )}
      {alerts.possibleDoubleCounts > 0 && (
        <AlertChip href={DOUBLE_COUNTS_HREF} testId="alert-double-counts">
          {alerts.possibleDoubleCounts} may be counted twice
        </AlertChip>
      )}
      {alerts.possibleCardPayments > 0 && (
        <AlertChip href={CARD_PAYMENTS_HREF} testId="alert-card-payments">
          {alerts.possibleCardPayments} may be card payment
          {alerts.possibleCardPayments === 1 ? "" : "s"}
        </AlertChip>
      )}
      {alerts.untyped > 0 && (
        <AlertChip href={UNTYPED_HREF} testId="alert-untyped">
          {alerts.untyped} not counted: not typed yet
        </AlertChip>
      )}
      {alerts.notConverted > 0 && (
        <span
          className="rounded-full bg-muted px-2 py-1 text-xs text-muted-foreground"
          title="These have no exchange rate to AED yet, so they aren't counted."
          data-testid="alert-not-converted"
        >
          {alerts.notConverted} not counted: no rate yet
        </span>
      )}
    </>
  );
}

/**
 * "Paid from" (S-29.2): spend in the same range, countries and filters (S-34.4) by the account
 * or card that paid it, plus cash and what no statement shows. The user's own: never asked for during "view as",
 * when the API refuses it anyway (§13).
 */
function PaidFromPanel({
  filters,
  currency,
  context,
}: {
  filters: OverviewFilters;
  currency: string;
  context: BehindContext;
}) {
  const path = paidFromPath(filters);
  const [items, setItems] = useState<PaidFromSlice[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", path).then((result) => {
      if (!live) return;
      setFailed(!result.ok);
      setItems(result.ok ? parsePaidFrom(result.data).items : []);
    });
    return () => {
      live = false;
    };
  }, [path]);

  return (
    <Panel title="Paid from" testId="paid-from">
      {failed ? (
        <p className="text-sm text-muted-foreground">Couldn&apos;t load this right now.</p>
      ) : items === null ? (
        <div aria-busy="true" className="h-16 animate-pulse rounded-md bg-muted" />
      ) : (
        <BarList
          currency={currency}
          rows={items.map((item) => {
            const selector = accountSelector(item.key);
            return {
              key: item.key,
              label: item.name,
              amount: item.amount,
              href: behindHref(selector, item, context, false),
              note: fixLabel(selector, item, false),
            };
          })}
        />
      )}
    </Panel>
  );
}

function Empty() {
  return <p className="text-sm text-muted-foreground">No spending in this range.</p>;
}

type BarRow = {
  key: string;
  label: string;
  amount: Amount;
  /** The invoices or bank rows behind the amount (S-34.9); null when nothing is behind it. */
  href?: string | null;
  /** "12 to fix", on a row of what is missing. */
  note?: string | null;
  /** A category with sub-categories: the chevron shows them. */
  onDrill?: () => void;
};

/** Horizontal bars, widest first. A row opens what is behind it; a category with
 * sub-categories also has a chevron that shows them. */
/** The date range and country, with the quick ranges (S-35.8). `idPrefix` keeps the ids apart
 * while the phone's panel and the page both hold them. */
function RangeFields({
  idPrefix,
  filters,
  shown,
  onChange,
}: {
  idPrefix: string;
  filters: OverviewFilters;
  shown: { dateFrom: string; dateTo: string };
  onChange: (next: Partial<OverviewFilters>) => void;
}) {
  const id = (name: string) => `${idPrefix}overview-${name}`;
  return (
    <div className="flex flex-col gap-4">
      <DatePresets
        range={{ dateFrom: filters.dateFrom, dateTo: filters.dateTo }}
        onChange={(range) => onChange(range)}
      />
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        <div className="flex flex-col gap-field">
          <Label htmlFor={id("from")}>From</Label>
          <Input
            id={id("from")}
            type="date"
            value={filters.dateFrom || shown.dateFrom}
            onChange={(e) => onChange({ dateFrom: e.target.value })}
          />
        </div>
        <div className="flex flex-col gap-field">
          <Label htmlFor={id("to")}>To</Label>
          <Input
            id={id("to")}
            type="date"
            value={filters.dateTo || shown.dateTo}
            onChange={(e) => onChange({ dateTo: e.target.value })}
          />
        </div>
        <div className="flex flex-col gap-field">
          <Label htmlFor={id("country")}>Country</Label>
          <NativeSelect
            id={id("country")}
            value={filters.country}
            onChange={(e) => onChange({ country: e.target.value })}
          >
            <option value="">All</option>
            {COUNTRIES.map((c) => (
              <option key={c.code} value={c.code}>
                {c.label}
              </option>
            ))}
          </NativeSelect>
        </div>
        {filters.country && (
          <div className="flex items-end">
            <Button
              type="button"
              variant="ghost"
              onClick={() => onChange({ country: DEFAULT_OVERVIEW_FILTERS.country })}
            >
              All countries
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}

/** The page's shape while its first answer loads (S-35.8): the number cards, the trend and the
 * panels, so nothing jumps when the figures arrive. */
function OverviewPlaceholder() {
  const block = "animate-pulse rounded-xl bg-muted";
  return (
    <div className="flex flex-col gap-section" aria-hidden data-testid="overview-placeholder">
      {[0, 1].map((group) => (
        <div key={group} className="flex flex-col gap-2">
          <div className="h-6 w-32 animate-pulse rounded-md bg-muted" />
          <div className="grid gap-4 sm:grid-cols-2">
            <div className={cn(block, "h-24")} />
            <div className={cn(block, "h-24")} />
          </div>
        </div>
      ))}
      <div className={cn(block, "h-64")} />
      <div className="grid gap-4 lg:grid-cols-2">
        <div className={cn(block, "h-72")} />
        <div className={cn(block, "h-72")} />
      </div>
    </div>
  );
}

function BarList({ rows, currency }: { rows: BarRow[]; currency: string }) {
  if (rows.length === 0) return <Empty />;
  // Rows without a chevron keep its space, so every track is as wide and bar lengths compare.
  const drillable = rows.some((r) => r.onDrill);
  const largest = Math.max(...rows.map((r) => Number(r.amount.aed)), 0);
  return (
    <ul className="flex flex-col gap-1 text-sm">
      {rows.map((row) => {
        const width = largest > 0 ? (Number(row.amount.aed) / largest) * 100 : 0;
        const content = (
          <>
            <span className="flex items-baseline justify-between gap-2">
              <span className="min-w-0 truncate">
                {row.label}
                {row.note && (
                  <span className="text-amber-700 dark:text-amber-300"> · {row.note}</span>
                )}
              </span>
              <span className="shrink-0 tabular-nums">{shownAmount(row.amount, currency)}</span>
            </span>
            <span
              className="mt-1 block h-2 rounded-full bg-muted"
              aria-hidden
              data-testid="bar-track"
            >
              <span
                className="block h-2 rounded-full bg-(--chart-2)"
                style={{ width: `${Math.max(width, 1)}%` }}
              />
            </span>
          </>
        );
        const box = "block min-w-0 flex-1 rounded-md px-2 py-1";
        return (
          <li key={row.key} className="flex items-center gap-1" data-testid="bar-row">
            {row.href ? (
              <Link href={row.href} className={cn(box, "hover:bg-muted/50")}>
                {content}
              </Link>
            ) : (
              <div className={box}>{content}</div>
            )}
            {row.onDrill && (
              <button
                type="button"
                onClick={row.onDrill}
                className="flex size-10 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-muted/50 hover:text-foreground md:size-8"
                aria-label={`${row.label}: show sub-categories`}
                title="Show sub-categories"
              >
                <ChevronRight className="size-4" aria-hidden />
              </button>
            )}
            {!row.onDrill && drillable && (
              <span
                className="size-10 shrink-0 md:size-8"
                aria-hidden
                data-testid="bar-drill-space"
              />
            )}
          </li>
        );
      })}
    </ul>
  );
}
