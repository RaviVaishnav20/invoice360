import Link from "next/link";
import { ChevronRight } from "lucide-react";

import { Panel } from "@/components/overview/panels";
import { formatMoney } from "@/lib/invoices";
import {
  TAX_PAGE,
  insightsRangeToParams,
  taxKindLabel,
  taxOriginalLabel,
  type InsightsRange,
  type TaxAmount,
  type TaxPaid,
} from "@/lib/insights";
import { countryLabel } from "@/lib/overview";

/** The full tax page for the same range. */
export function taxPageHref(range: InsightsRange): string {
  const query = insightsRangeToParams(range).toString();
  return query ? `${TAX_PAGE}?${query}` : TAX_PAGE;
}

function Shown({ amount, currency }: { amount: TaxAmount; currency: string | null }) {
  const original = taxOriginalLabel(amount, currency);
  return (
    <span className="ml-auto text-right whitespace-nowrap tabular-nums">
      {formatMoney(amount.aed, "AED")}
      {original && <span className="text-muted-foreground"> · {original}</span>}
    </span>
  );
}

/**
 * Tax paid, in short (S-34.17): each country's total by kind of tax, AED first. The month by
 * month tables and the CSV are on their own page.
 */
export function TaxSummaryPanel({
  data,
  range,
  className,
}: {
  data: TaxPaid;
  range: InsightsRange;
  className?: string;
}) {
  return (
    <Panel
      title={
        <span className="flex items-center justify-between gap-2">
          <span>Tax paid</span>
          <Link
            href={taxPageHref(range)}
            className="inline-flex items-center gap-0.5 text-xs font-normal text-muted-foreground hover:text-foreground"
            data-testid="tax-see-all"
          >
            By month
            <ChevronRight className="size-3.5" aria-hidden />
          </Link>
        </span>
      }
      testId="tax-summary"
      className={className}
    >
      {data.groups.length === 0 ? (
        <p className="text-sm text-muted-foreground">No GST or VAT on your bills in this range.</p>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto text-sm">
          {data.groups.map((group) => (
            <div key={`${group.country}-${group.currency}`} data-testid="tax-summary-group">
              <div className="flex flex-wrap items-baseline gap-x-3 font-medium">
                <span className="shrink-0">
                  {countryLabel(group.country)}
                  {group.currency ? ` · ${group.currency}` : ""}
                </span>
                <Shown amount={group.total} currency={group.currency} />
              </div>
              {group.kinds.length > 1 && (
                <dl className="mt-0.5 flex flex-col gap-0.5 text-xs">
                  {group.kinds.map((kind) => {
                    const amount = group.byKind[kind];
                    return amount ? (
                      <div key={kind} className="flex items-baseline justify-between gap-3">
                        <dt className="text-muted-foreground">{taxKindLabel(kind)}</dt>
                        <dd>
                          <Shown amount={amount} currency={group.currency} />
                        </dd>
                      </div>
                    ) : null;
                  })}
                </dl>
              )}
              <p className="text-xs text-muted-foreground">
                {group.kinds.length === 1 ? `${taxKindLabel(group.kinds[0])} · ` : ""}
                {group.invoices} {group.invoices === 1 ? "bill" : "bills"}
              </p>
            </div>
          ))}
        </div>
      )}
    </Panel>
  );
}
