"use client";

import { useEffect, useState } from "react";
import { ChevronRight } from "lucide-react";

import { useRestoreOnReturn } from "@/components/shell/return-place";
import { FromLink } from "@/components/shell/back-link";
import { DisplayCurrencyBadge } from "@/components/invoices/display-currency-badge";
import { NumberCard, Panel } from "@/components/overview/panels";
import { ConsumablesChart } from "@/components/recurring/consumables-chart";
import { useViewAs } from "@/components/shell/view-as";
import { callApi } from "@/lib/api";
import { formatInvoiceDate } from "@/lib/invoices";
import { shownAmount } from "@/lib/overview";
import {
  RECURRING_PATH,
  estimateNote,
  frequencyLabel,
  hasNoSpend,
  localToday,
  longMonth,
  parseRecurring,
  perPeriod,
  productHref,
  purchasesLabel,
  contractLabel,
  renewalLabel,
  subscriptionAmount,
  subscriptionHref,
  subscriptionDetails,
  subscriptionsNote,
  type Recurring,
  type Subscriptions,
} from "@/lib/recurring";

/**
 * The Recurring tab (S-21.1): what everyday purchases cost each month, next month's estimate, the
 * products bought regularly and the subscriptions with their renewal dates (S-21.3). Every sum is
 * worked out by the API; the page only shows it.
 */
export function RecurringSpend() {
  const [data, setData] = useState<Recurring | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Coming back from a detail page opens the list where it was left (S-34.10).
  useRestoreOnReturn(data !== null || error !== null);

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

  const currency = data?.displayCurrency ?? "AED";
  const lastMonth = data?.months.at(-2);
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
            {data.estimate ? (
              <NumberCard
                label={`${longMonth(data.estimate.month)} estimate`}
                value={data.estimate.amount}
                currency={currency}
                note={estimateNote(data.estimate.basedOn)}
                testId="card-estimate"
                className="col-span-2 lg:col-span-1"
              />
            ) : (
              <div
                className="col-span-2 rounded-xl border p-4 lg:col-span-1"
                data-testid="card-estimate"
              >
                <p className="text-xs text-muted-foreground">Next month estimate</p>
                <p className="mt-1 text-sm text-muted-foreground">
                  Needs one full month of purchases.
                </p>
              </div>
            )}
            {lastMonth && (
              <NumberCard
                label={longMonth(lastMonth.month)}
                value={lastMonth.amount}
                currency={currency}
                testId="card-last-month"
              />
            )}
            {thisMonth && (
              <NumberCard
                label={`${longMonth(thisMonth.month)} so far`}
                value={thisMonth.amount}
                currency={currency}
                testId="card-this-month"
              />
            )}
          </div>

          <Panel title="Monthly consumables spend" testId="consumables">
            {hasNoSpend(data.months) ? (
              <p className="text-sm text-muted-foreground">
                No everyday purchases yet. Groceries and other things you buy again and again show
                up here.
              </p>
            ) : (
              <ConsumablesChart months={data.months} currency={currency} />
            )}
          </Panel>

          <Panel title="Bought regularly" testId="products">
            {data.products.length > 0 && (
              <p className="-mt-1 text-xs text-muted-foreground">
                Open a product to see its price over time and which store is cheaper.
              </p>
            )}
            {data.products.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                Nothing yet. A product shows up here once you&apos;ve bought it 3 times at fairly
                regular intervals.
              </p>
            ) : (
              <ul className="divide-y text-sm">
                {data.products.map((p) => (
                  <li key={p.id} data-testid="product">
                    <FromLink
                      href={productHref(p.id)}
                      className="-mx-2 flex items-center justify-between gap-3 rounded-md px-2 py-2 hover:bg-muted"
                    >
                      <span className="min-w-0">
                        <span className="block truncate font-medium">{p.name}</span>
                        <span className="text-xs text-muted-foreground">
                          {frequencyLabel(p.avgGapDays)} · {purchasesLabel(p.purchases)} · last{" "}
                          {formatInvoiceDate(p.lastBoughtOn)}
                        </span>
                      </span>
                      <span className="ml-auto shrink-0 text-right">
                        {p.monthly ? (
                          <>
                            <span className="block tabular-nums">
                              {shownAmount(p.monthly, currency)}
                            </span>
                            <span className="text-xs text-muted-foreground">a month</span>
                          </>
                        ) : (
                          <span className="text-xs text-muted-foreground">New this month</span>
                        )}
                      </span>
                      <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                    </FromLink>
                  </li>
                ))}
              </ul>
            )}
          </Panel>

          <SubscriptionsPanel subscriptions={data.subscriptions} currency={currency} />
        </>
      )}
    </div>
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
