"use client";

import { useEffect, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ChevronRight } from "lucide-react";

import { useRestoreOnReturn } from "@/components/shell/return-place";
import { FromLink } from "@/components/shell/back-link";
import { DisplayCurrencyBadge } from "@/components/invoices/display-currency-badge";
import { NumberCard, Panel } from "@/components/overview/panels";
import { MonthlySpendChart } from "@/components/recurring/monthly-spend-chart";
import { NativeSelect } from "@/components/ui/native-select";
import { SortableHeader } from "@/components/ui/sortable-header";
import { useViewAs } from "@/components/shell/view-as";
import { callApi } from "@/lib/api";
import { formatInvoiceDate, formatMoney } from "@/lib/invoices";
import { shownAmount } from "@/lib/overview";
import {
  RECURRING_PATH,
  boughtQuantity,
  categoryKey,
  categoryLabel,
  categoryRows,
  itemsLabel,
  localToday,
  longMonth,
  monthlySpend,
  parseRecurring,
  perPeriod,
  pricePer,
  productHref,
  productsIn,
  rhythmLabel,
  selectedCategory,
  shareLabel,
  contractLabel,
  renewalLabel,
  subscriptionAmount,
  subscriptionHref,
  subscriptionDetails,
  subscriptionsNote,
  type Recurring,
  type RecurringProduct,
  type Subscriptions,
} from "@/lib/recurring";
import { sortRows, type SortColumn } from "@/lib/sort";
import { useUrlSort } from "@/lib/use-url-sort";

const CATEGORY_PARAM = "category";
const SORT_KEYS = ["product", "times", "quantity", "spent", "price", "last"] as const;
type SortKey = (typeof SORT_KEYS)[number];

// Amounts sort by AED, whatever currency the page shows them in.
const SORT: Record<SortKey, SortColumn<RecurringProduct>> = {
  product: { kind: "text", value: (p) => p.name },
  times: { kind: "number", value: (p) => p.purchases },
  quantity: { kind: "number", value: (p) => p.quantity },
  spent: { kind: "number", value: (p) => p.spent.aed },
  price: { kind: "number", value: (p) => p.averagePrice?.aed },
  last: { kind: "date", value: (p) => p.lastBoughtOn },
};

/**
 * The Recurring tab (S-21.1, S-34.16): what the things bought often cost. Headline numbers, then
 * spend per month and per category with a category filter, then every product bought on 3 or more
 * days in the last 6 months, then the subscriptions with their renewal dates (S-21.3). Every sum
 * is worked out by the API; the page only shows and filters it. The filter and the table's sort
 * are kept in the URL, so Back returns to them.
 */
export function RecurringSpend() {
  const [data, setData] = useState<Recurring | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Coming back from a detail page opens the list where it was left (S-34.10).
  useRestoreOnReturn(data !== null || error !== null);
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", RECURRING_PATH).then((result) => {
      if (!live) return;
      if (result.ok) {
        setData(parseRecurring(result.data));
        setError(null);
      } else {
        setError(result.message);
      }
    });
    return () => {
      live = false;
    };
  }, []);

  const asked = searchParams.get(CATEGORY_PARAM);
  // A category no longer in the data (or a stale link) reads as no filter.
  const filter =
    data && asked !== null && selectedCategory(data.categories, asked) !== null ? asked : null;

  function setFilter(next: string | null) {
    const params = new URLSearchParams(searchParams.toString());
    if (next === null) params.delete(CATEGORY_PARAM);
    else params.set(CATEGORY_PARAM, next);
    const query = params.toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  }

  const currency = data?.displayCurrency ?? "AED";
  const thisMonth = data?.months.at(-1);

  return (
    <div className="flex flex-col gap-4" aria-busy={data === null && error === null}>
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold">Recurring</h1>
        {data && <DisplayCurrencyBadge currency={data.displayCurrency} />}
      </div>

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      {data && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-3">
            <NumberCard
              label={thisMonth ? `${longMonth(thisMonth)} so far` : "This month"}
              value={data.headline.thisMonth}
              currency={currency}
              note="On things you buy often"
              testId="card-this-month"
            />
            {data.headline.averageMonth ? (
              <NumberCard
                label="Average a month"
                value={data.headline.averageMonth}
                currency={currency}
                note="Over the full months"
                testId="card-average"
              />
            ) : (
              <div className="rounded-xl border p-4" data-testid="card-average">
                <p className="text-xs text-muted-foreground">Average a month</p>
                <p className="mt-1 text-sm text-muted-foreground">Needs one full month.</p>
              </div>
            )}
            <div
              className="col-span-2 rounded-xl border p-4 lg:col-span-1"
              data-testid="card-share"
            >
              <p className="text-xs text-muted-foreground">Share of spending</p>
              <p className="mt-1 text-xl font-semibold tabular-nums sm:text-2xl">
                {data.headline.share === null ? "-" : `${Number(data.headline.share)}%`}
              </p>
              <p className="mt-1 text-xs text-muted-foreground">
                {data.headline.share === null
                  ? shareLabel(null)
                  : "Of all spending in the last 6 months"}
              </p>
            </div>
          </div>

          <CategoryPanel data={data} filter={filter} onFilter={setFilter} />
          <ProductsPanel data={data} filter={filter} />
          <SubscriptionsPanel subscriptions={data.subscriptions} currency={currency} />
        </>
      )}
    </div>
  );
}

/** Spend per month for the filter, and the categories under it; a click on one filters by it. */
function CategoryPanel({
  data,
  filter,
  onFilter,
}: {
  data: Recurring;
  filter: string | null;
  onFilter: (next: string | null) => void;
}) {
  const currency = data.displayCurrency;
  const picked = selectedCategory(data.categories, filter);
  const rows = categoryRows(data.categories, filter);
  const largest = Math.max(...rows.map((r) => Number(r.total.aed)), 0);
  const top = data.categories.filter((c) => c.parentId === null);
  const title = picked ? categoryLabel(picked.name) : "Things bought often";

  return (
    <Panel title="Spend by category" testId="categories">
      {data.categories.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          Nothing yet. Something you buy on 3 or more days in 6 months shows up here, with what it
          costs each month.
        </p>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor="recurring-category" className="sr-only">
              Category
            </label>
            <NativeSelect
              id="recurring-category"
              value={filter ?? ""}
              onChange={(e) => onFilter(e.target.value || null)}
              className="w-auto max-w-full"
              data-testid="category-filter"
            >
              <option value="">All categories</option>
              {top.map((c) => (
                <CategoryOptions key={categoryKey(c)} top={c} data={data} />
              ))}
            </NativeSelect>
            {picked && (
              <span className="text-sm text-muted-foreground tabular-nums">
                {shownAmount(picked.total, currency)} · {itemsLabel(picked.items)}
              </span>
            )}
          </div>

          <MonthlySpendChart
            months={data.months}
            amounts={monthlySpend(data, filter)}
            currency={currency}
            title={title}
          />

          {rows.length > 0 && (
            <ul className="flex flex-col gap-1 text-sm" data-testid="category-rows">
              {rows.map((row) => {
                // A row for items placed directly on the chosen category filters nothing new.
                const self = row.parentId !== null && row.id === row.parentId;
                const width = largest > 0 ? (Number(row.total.aed) / largest) * 100 : 0;
                const body = (
                  <>
                    <span className="flex items-baseline justify-between gap-3">
                      <span className="min-w-0 truncate font-medium">
                        {self ? `${categoryLabel(row.name)} (other)` : categoryLabel(row.name)}
                      </span>
                      <span className="shrink-0 text-right whitespace-nowrap tabular-nums">
                        {shownAmount(row.total, currency)}
                        <span className="ml-2 text-xs text-muted-foreground">
                          {itemsLabel(row.items)}
                        </span>
                      </span>
                    </span>
                    <span className="mt-1 block h-1.5 rounded-full bg-muted">
                      <span
                        className="block h-1.5 rounded-full bg-(--chart-2)"
                        style={{ width: `${width}%` }}
                      />
                    </span>
                  </>
                );
                return (
                  <li key={`${row.parentId}:${row.id}`} data-testid="category-row">
                    {self ? (
                      <div className="px-2 py-1.5">{body}</div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => onFilter(categoryKey(row))}
                        className="-mx-0 block w-full rounded-md px-2 py-1.5 text-left hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none"
                      >
                        {body}
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
    </Panel>
  );
}

/** A top-level category and its sub-categories, as options of the filter. */
function CategoryOptions({ top, data }: { top: Recurring["categories"][number]; data: Recurring }) {
  const children = data.categories.filter(
    (c) => c.parentId !== null && c.parentId === top.id && c.id !== top.id,
  );
  return (
    <>
      <option value={categoryKey(top)}>{categoryLabel(top.name)}</option>
      {children.map((c) => (
        <option key={c.id} value={c.id ?? ""}>
          {"\u00a0\u00a0"}
          {categoryLabel(c.name)}
        </option>
      ))}
    </>
  );
}

/** Every product bought often under the filter, sortable by any column. */
function ProductsPanel({ data, filter }: { data: Recurring; filter: string | null }) {
  const currency = data.displayCurrency;
  const [sort, sortBy] = useUrlSort(SORT_KEYS, "products-");
  const rows = sortRows(productsIn(data.products, filter), SORT, sort);
  const header = { state: sort, onSort: sortBy };
  const th = "px-1 py-1.5 font-normal";
  return (
    <Panel title="Bought often" testId="products">
      {data.products.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          Nothing yet. A product shows up here once you&apos;ve bought it on 3 days in the last 6
          months.
        </p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing bought often in this category.</p>
      ) : (
        <>
          <p className="-mt-1 text-xs text-muted-foreground">
            Bought on 3 or more days in the last 6 months. Open one to see its price over time.
          </p>
          <div className="-mx-1 overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-muted-foreground">
                <tr>
                  <SortableHeader {...header} label="Product" sortKey="product" className={th} />
                  <SortableHeader
                    {...header}
                    label="Times"
                    sortKey="times"
                    numeric
                    className={th}
                  />
                  <SortableHeader
                    {...header}
                    label="Quantity"
                    sortKey="quantity"
                    numeric
                    className={`hidden sm:table-cell ${th}`}
                  />
                  <SortableHeader
                    {...header}
                    label="Spent"
                    sortKey="spent"
                    numeric
                    className={th}
                  />
                  <SortableHeader
                    {...header}
                    label="Average price"
                    sortKey="price"
                    numeric
                    className={`hidden md:table-cell ${th}`}
                  />
                  <SortableHeader
                    {...header}
                    label="Last bought"
                    sortKey="last"
                    numeric
                    className={`hidden sm:table-cell ${th}`}
                  />
                  <th scope="col" className="w-4">
                    <span className="sr-only">Open</span>
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {rows.map((p) => {
                  const rhythm = rhythmLabel(p);
                  return (
                    <tr key={p.id} data-testid="product" className="hover:bg-muted">
                      <td className="w-full max-w-0 px-1 py-2">
                        <FromLink href={productHref(p.id)} className="block truncate font-medium">
                          {p.name}
                        </FromLink>
                        {rhythm && (
                          <span className="block truncate text-xs text-muted-foreground">
                            {rhythm}
                          </span>
                        )}
                      </td>
                      <td className="px-1 py-2 text-right tabular-nums">{p.purchases}</td>
                      <td className="hidden px-1 py-2 text-right whitespace-nowrap tabular-nums sm:table-cell">
                        {boughtQuantity(p)}
                      </td>
                      <td className="px-1 py-2 text-right font-medium whitespace-nowrap tabular-nums">
                        {shownAmount(p.spent, currency)}
                      </td>
                      <td className="hidden px-1 py-2 text-right whitespace-nowrap tabular-nums md:table-cell">
                        {p.averagePrice ? (
                          <>
                            {shownAmount(p.averagePrice, currency)}{" "}
                            <span className="text-xs text-muted-foreground">
                              {pricePer(p.priceUnit)}
                            </span>
                          </>
                        ) : (
                          formatMoney(null, null)
                        )}
                      </td>
                      <td className="hidden px-1 py-2 text-right whitespace-nowrap text-muted-foreground sm:table-cell">
                        {formatInvoiceDate(p.lastBoughtOn)}
                      </td>
                      <td className="py-2 pr-1">
                        <FromLink
                          href={productHref(p.id)}
                          aria-label={`Open ${p.name}`}
                          tabIndex={-1}
                        >
                          <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
                        </FromLink>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </Panel>
  );
}

function SubscriptionsPanel({
  subscriptions,
  currency,
}: {
  subscriptions: Subscriptions;
  currency: string;
}) {
  const today = localToday();
  const viewingAs = useViewAs() !== null;
  const { items, monthlyTotal, counted } = subscriptions;
  return (
    <Panel title="Subscriptions" testId="subscriptions">
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No subscriptions yet. Bills for Netflix, iCloud and other services that renew on their own
          show up here.
        </p>
      ) : (
        <>
          {counted > 0 && (
            <div
              className="-mt-1 flex flex-wrap items-baseline gap-x-2"
              data-testid="subscriptions-total"
            >
              <span className="text-lg font-semibold tabular-nums">
                {shownAmount(monthlyTotal, currency)}
              </span>
              <span className="text-xs text-muted-foreground">{subscriptionsNote(counted)}</span>
            </div>
          )}
          <ul className="divide-y text-sm">
            {items.map((s) => {
              const details = subscriptionDetails(s);
              const per = perPeriod(s.period);
              const contract = contractLabel(s);
              // A contract's own page is private to its owner: no link to it during "view as".
              const href = viewingAs && !s.lastInvoiceId ? null : subscriptionHref(s);
              const className = `-mx-2 flex items-center justify-between gap-3 rounded-md px-2 py-2 ${
                href ? "hover:bg-muted" : ""
              } ${s.active ? "" : "text-muted-foreground"}`;
              const body = (
                <>
                  <span className="min-w-0">
                    <span className="block truncate font-medium">{s.name}</span>
                    {details && (
                      <span className="block truncate text-xs text-muted-foreground">
                        {details}
                      </span>
                    )}
                    <span className="block text-xs text-muted-foreground" data-testid="renewal">
                      {renewalLabel(s, today)}
                    </span>
                    {contract && (
                      <span className="block text-xs text-muted-foreground" data-testid="contract">
                        {contract}
                      </span>
                    )}
                  </span>
                  <span className="ml-auto shrink-0 text-right">
                    <span className="block tabular-nums">{subscriptionAmount(s, currency)}</span>
                    {per && <span className="text-xs text-muted-foreground">{per}</span>}
                  </span>
                  {href && (
                    <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                  )}
                </>
              );
              return (
                <li key={s.key} data-testid="subscription">
                  {href ? (
                    <FromLink href={href} className={className}>
                      {body}
                    </FromLink>
                  ) : (
                    <div className={className}>{body}</div>
                  )}
                </li>
              );
            })}
          </ul>
        </>
      )}
    </Panel>
  );
}
