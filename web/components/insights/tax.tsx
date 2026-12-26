"use client";

import { Download } from "lucide-react";

import { Panel } from "@/components/overview/panels";
import { buttonVariants } from "@/components/ui/button";
import { SortableHeader } from "@/components/ui/sortable-header";
import { formatMoney } from "@/lib/invoices";
import {
  taxCsvHref,
  taxKindLabel,
  taxOriginalLabel,
  type InsightsRange,
  type TaxAmount,
  type TaxGroup,
  type TaxPaid,
} from "@/lib/insights";
import { countryLabel, monthLabel } from "@/lib/overview";
import { sortRows, type SortColumn, type SortState } from "@/lib/sort";
import { useUrlSort } from "@/lib/use-url-sort";
import { cn } from "@/lib/utils";

/**
 * Tax paid in Insights (S-23.2): GST parts and VAT, one table per country and currency, month by
 * month. AED first, the amount as printed under it. Every sum is worked out by the API.
 */
export function TaxPanel({
  data,
  range,
  title = "Tax paid",
}: {
  data: TaxPaid;
  range: InsightsRange;
  title?: string;
}) {
  // One sort for every country's table: month, total, or a kind of tax (S-34.13).
  const keys = ["month", "total", ...new Set(data.groups.flatMap((g) => g.kinds))];
  const [sort, sortBy] = useUrlSort(keys, "tax-");
  return (
    <Panel
      title={
        <span className="flex flex-wrap items-center justify-between gap-2">
          <span>{title}</span>
          {data.groups.length > 0 && (
            <a
              href={taxCsvHref(range)}
              download
              data-testid="tax-csv"
              className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
            >
              <Download aria-hidden />
              Download CSV
            </a>
          )}
        </span>
      }
      testId="tax"
    >
      {data.groups.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No tax in this range. GST and VAT printed on your bills show here.
        </p>
      ) : (
        <div className="flex flex-col gap-5">
          {data.groups.map((group) => (
            <TaxTable
              key={`${group.country}-${group.currency}`}
              group={group}
              sort={sort}
              onSort={sortBy}
            />
          ))}
        </div>
      )}
    </Panel>
  );
}

type TaxMonth = TaxGroup["months"][number];

/** How a column of a tax table sorts: months old to new, amounts by AED. */
function taxColumn(key: string): SortColumn<TaxMonth> {
  if (key === "month") return { kind: "date", value: (m) => m.month };
  if (key === "total") return { kind: "number", value: (m) => m.total.aed };
  return { kind: "number", value: (m) => m.byKind[key]?.aed };
}

function TaxTable({
  group,
  sort,
  onSort,
}: {
  group: TaxGroup;
  sort: SortState<string>;
  onSort: (key: string) => void;
}) {
  const columns = [...group.kinds];
  const months = sort
    ? sortRows(group.months, { [sort.key]: taxColumn(sort.key) }, sort)
    : group.months;
  const showTotal = columns.length > 1;
  const title = `${countryLabel(group.country)}${group.currency ? ` · ${group.currency}` : ""}`;
  return (
    <div data-testid="tax-group">
      <div className="mb-1 flex items-baseline justify-between gap-2">
        <h3 className="text-sm font-medium">{title}</h3>
        <p className="text-sm text-muted-foreground tabular-nums">
          <Cell amount={group.total} currency={group.currency} inline />
        </p>
      </div>
      <TaxList group={group} />
      <div className="-mx-1 hidden overflow-x-auto sm:block">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-muted-foreground">
            <tr>
              <SortableHeader
                label="Month"
                sortKey="month"
                state={sort}
                onSort={onSort}
                className="px-1 py-1.5 font-normal"
              />
              {columns.map((kind) => (
                <SortableHeader
                  key={kind}
                  label={taxKindLabel(kind)}
                  sortKey={kind}
                  state={sort}
                  onSort={onSort}
                  numeric
                  className="px-1 py-1.5 pl-3 font-normal whitespace-nowrap"
                />
              ))}
              {showTotal && (
                <SortableHeader
                  label="Total"
                  sortKey="total"
                  state={sort}
                  onSort={onSort}
                  numeric
                  className="px-1 py-1.5 pl-3 font-normal"
                />
              )}
            </tr>
          </thead>
          <tbody className="divide-y">
            {months.map((month) => (
              <tr key={month.month} data-testid="tax-month">
                <td className="px-1 py-2 align-top whitespace-nowrap">{monthLabel(month.month)}</td>
                {columns.map((kind) => (
                  <td key={kind} className="px-1 py-2 pl-3 text-right align-top">
                    <Cell amount={month.byKind[kind]} currency={group.currency} />
                  </td>
                ))}
                {showTotal && (
                  <td className="px-1 py-2 pl-3 text-right align-top font-medium">
                    <Cell amount={month.total} currency={group.currency} />
                  </td>
                )}
              </tr>
            ))}
          </tbody>
          {group.months.length > 1 && (
            <tfoot className="border-t font-medium">
              <tr>
                <th scope="row" className="px-1 py-2 text-left align-top font-medium">
                  Total
                </th>
                {columns.map((kind) => (
                  <td key={kind} className="px-1 py-2 pl-3 text-right align-top">
                    <Cell amount={group.byKind[kind]} currency={group.currency} />
                  </td>
                ))}
                {showTotal && (
                  <td className="px-1 py-2 pl-3 text-right align-top">
                    <Cell amount={group.total} currency={group.currency} />
                  </td>
                )}
              </tr>
            </tfoot>
          )}
        </table>
      </div>
    </div>
  );
}

/** On a phone: a row per month with its total, and the kinds of tax on one line under it. */
function TaxList({ group }: { group: TaxGroup }) {
  const several = group.kinds.length > 1;
  return (
    <ul className="divide-y text-sm sm:hidden">
      {group.months.map((month) => (
        <li key={month.month} className="flex flex-col gap-0.5 py-2" data-testid="tax-month-item">
          <div className="flex items-baseline justify-between gap-2">
            <span>{monthLabel(month.month)}</span>
            <span className="font-medium tabular-nums">
              <Cell amount={month.total} currency={group.currency} inline />
            </span>
          </div>
          {several && (
            <p className="text-xs text-muted-foreground tabular-nums">
              {group.kinds
                .filter((kind) => month.byKind[kind])
                .map((kind) => `${taxKindLabel(kind)} ${kindAmount(month.byKind[kind], group)}`)
                .join(" · ")}
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}

/** A kind's amount in the phone list: as printed when that's another currency, else AED. */
function kindAmount(amount: TaxAmount, group: TaxGroup): string {
  return taxOriginalLabel(amount, group.currency) ?? formatMoney(amount.aed, "AED");
}

/** AED first; the amount as printed next to it (inline) or under it, when it's another currency. */
function Cell({
  amount,
  currency,
  inline = false,
}: {
  amount: TaxAmount | undefined;
  currency: string | null;
  inline?: boolean;
}) {
  if (!amount) return <span className="text-muted-foreground">{formatMoney(null, null)}</span>;
  const original = taxOriginalLabel(amount, currency);
  if (inline) {
    return (
      <>
        {formatMoney(amount.aed, "AED")}
        {original && ` · ${original}`}
      </>
    );
  }
  return (
    <span className="flex flex-col items-end whitespace-nowrap tabular-nums">
      <span>{formatMoney(amount.aed, "AED")}</span>
      {original && <span className="text-xs font-normal text-muted-foreground">{original}</span>}
    </span>
  );
}
