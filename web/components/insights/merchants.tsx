"use client";

import { Panel } from "@/components/overview/panels";
import { SortableHeader } from "@/components/ui/sortable-header";
import { formatInvoiceDate, formatMoney } from "@/lib/invoices";
import { countryLabel, shownAmount } from "@/lib/overview";
import {
  isComparison,
  originalLabel,
  visitsLabel,
  type MerchantRow,
  type Merchants,
} from "@/lib/insights";
import { sortRows, type SortColumn } from "@/lib/sort";
import { useUrlSort } from "@/lib/use-url-sort";

const SORT_KEYS = ["merchant", "purchases", "average", "last", "spend"] as const;
type SortKey = (typeof SORT_KEYS)[number];

// Amounts sort by AED, whatever currency the page shows them in.
const SORT: Record<SortKey, SortColumn<MerchantRow>> = {
  merchant: { kind: "text", value: (r) => r.name },
  purchases: { kind: "number", value: (r) => r.visits },
  average: { kind: "number", value: (r) => r.average?.aed },
  last: { kind: "date", value: (r) => r.lastVisit },
  spend: { kind: "number", value: (r) => r.spend.aed },
};

/** A merchant's name, with its country when another merchant in the list has the same name. */
function merchantName(row: MerchantRow, all: MerchantRow[]): string {
  const twin = all.some((m) => m.name === row.name && m.country !== row.country);
  return twin && row.country ? `${row.name} (${row.country})` : row.name;
}

/** Top merchants in Insights (S-23.1): where the money goes, with visits and the average bill. */
export function TopMerchantsPanel({ data }: { data: Merchants }) {
  const currency = data.displayCurrency;
  const [sort, sortBy] = useUrlSort(SORT_KEYS, "merchants-");
  const all = data.merchants;
  const rows = sortRows(all, SORT, sort);
  const header = { state: sort, onSort: sortBy };
  return (
    <Panel title="Top merchants" testId="insights-merchants">
      {rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">No spending in this range.</p>
      ) : (
        <div className="-mx-1 overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-muted-foreground">
              <tr>
                <SortableHeader
                  {...header}
                  label="Merchant"
                  sortKey="merchant"
                  className="px-1 py-1.5 font-normal"
                />
                <SortableHeader
                  {...header}
                  label="Purchases"
                  sortKey="purchases"
                  numeric
                  className="py-1.5 pr-1 pl-3 font-normal"
                />
                <SortableHeader
                  {...header}
                  label="Average"
                  sortKey="average"
                  numeric
                  className="hidden px-1 py-1.5 font-normal sm:table-cell"
                />
                <SortableHeader
                  {...header}
                  label="Last visit"
                  sortKey="last"
                  numeric
                  className="hidden px-1 py-1.5 font-normal whitespace-nowrap sm:table-cell"
                />
                <SortableHeader
                  {...header}
                  label="Spend"
                  sortKey="spend"
                  numeric
                  className="px-1 py-1.5 font-normal"
                />
              </tr>
            </thead>
            <tbody className="divide-y">
              {rows.map((row) => (
                <tr key={row.id ?? `name:${row.name}`} data-testid="insights-merchant">
                  <td className="w-full max-w-0 truncate px-1 py-2 font-medium">
                    {merchantName(row, all)}
                  </td>
                  <td className="py-2 pr-1 pl-3 text-right tabular-nums">{row.visits}</td>
                  <td className="hidden px-1 py-2 text-right whitespace-nowrap tabular-nums sm:table-cell">
                    {row.average ? shownAmount(row.average, currency) : formatMoney(null, null)}
                  </td>
                  <td className="hidden px-1 py-2 text-right whitespace-nowrap text-muted-foreground sm:table-cell">
                    {formatInvoiceDate(row.lastVisit)}
                  </td>
                  <td className="py-2 pr-1 pl-3 text-right font-medium whitespace-nowrap tabular-nums">
                    {shownAmount(row.spend, currency)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

/**
 * Platforms in Insights (S-23.1): spend on each platform (Amazon, Uber…) country by country, so
 * Amazon UAE and Amazon India sit side by side. Platforms in several countries come first.
 */
export function PlatformsPanel({ data }: { data: Merchants }) {
  const currency = data.displayCurrency;
  return (
    <Panel title="Platforms" testId="insights-platforms">
      {data.platforms.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No platform spending in this range. Shops like Amazon, Noon or Uber show here.
        </p>
      ) : (
        <ul className="flex flex-col gap-4">
          {data.platforms.map((platform) => {
            const largest = Math.max(...platform.countries.map((c) => Number(c.spend.aed)), 0);
            return (
              <li key={platform.name} data-testid="platform">
                <div className="flex items-baseline justify-between gap-3">
                  <p className="min-w-0 truncate font-medium">{platform.name}</p>
                  <p className="shrink-0 text-sm font-medium whitespace-nowrap tabular-nums">
                    {shownAmount(platform.spend, currency)}
                  </p>
                </div>
                {isComparison(platform) || platform.countries.length === 0 ? null : (
                  <p className="text-xs text-muted-foreground">
                    {countryLabel(platform.countries[0].country)} ·{" "}
                    {visitsLabel(platform.visits, "order")}
                    {platform.average && ` · ${shownAmount(platform.average, currency)} average`}
                  </p>
                )}
                {isComparison(platform) && (
                  <ul className="mt-2 flex flex-col gap-2 text-sm">
                    {platform.countries.map((row) => {
                      const width = largest > 0 ? (Number(row.spend.aed) / largest) * 100 : 0;
                      const original = originalLabel(row, currency);
                      return (
                        <li key={row.country ?? "unknown"} data-testid="platform-country">
                          <div className="flex items-baseline justify-between gap-3">
                            <span className="min-w-0 truncate">{countryLabel(row.country)}</span>
                            <span className="shrink-0 text-right whitespace-nowrap tabular-nums">
                              {shownAmount(row.spend, currency)}
                              {original && (
                                <span className="text-muted-foreground"> · {original}</span>
                              )}
                            </span>
                          </div>
                          <span className="mt-1 block h-2 rounded-full bg-muted" aria-hidden>
                            <span
                              className="block h-2 rounded-full bg-(--chart-2)"
                              style={{ width: `${Math.max(width, 1)}%` }}
                            />
                          </span>
                          <p className="mt-0.5 text-xs text-muted-foreground">
                            {visitsLabel(row.visits, "order")}
                            {row.average && ` · ${shownAmount(row.average, currency)} average`}
                          </p>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </Panel>
  );
}
