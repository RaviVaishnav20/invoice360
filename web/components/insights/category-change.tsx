import Link from "next/link";
import { cn } from "cn";

import { ChangeChip } from "@/components/insights/kpis";
import { Panel } from "@/components/overview/panels";
import { behindHref, categorySelector, type BehindContext } from "@/lib/behind";
import { changeLabel, changeTakeaway, signedAmount, type Changes } from "@/lib/insights";
import { categoryKey, categoryName, shownAmount } from "@/lib/overview";

/**
 * Change by category (S-34.17): each top-level category's spend now against the period before,
 * as bars either side of zero: grew to the right, shrank to the left. A row opens the invoices
 * behind its spend now (S-34.9). Before and now are in the tooltip.
 */
export function CategoryChangePanel({
  data,
  context,
  viewing,
  className,
}: {
  data: Changes;
  context: BehindContext;
  viewing: boolean;
  className?: string;
}) {
  const currency = data.displayCurrency;
  const rows = data.categories;
  const largest = Math.max(...rows.map((r) => Math.abs(Number(r.change.aed))), 0);
  const takeaway = changeTakeaway(rows, currency);
  return (
    <Panel title="Change by category" testId="category-change" className={className}>
      {rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing spent in either period.</p>
      ) : (
        <>
          {takeaway && (
            <p className="-mt-1 text-xs text-muted-foreground" data-testid="change-takeaway">
              {takeaway}
            </p>
          )}
          <ul className="-mx-1.5 flex min-h-0 flex-1 flex-col overflow-y-auto text-sm">
            {rows.map((row) => {
              const name = categoryName(row.name, row.cashUnaccounted);
              const value = Number(row.change.aed);
              const width = largest > 0 ? (Math.abs(value) / largest) * 100 : 0;
              const selector = categorySelector(row, null);
              const href = behindHref(selector, row, context, viewing);
              const tooltip = `${name}: ${shownAmount(row.before, currency)} before, ${shownAmount(row.now, currency)} now`;
              const content = (
                <>
                  <span className="w-28 shrink-0 truncate sm:w-36">{name}</span>
                  <span className="grid flex-1 grid-cols-2" aria-hidden>
                    <span className="flex justify-end border-r border-border">
                      {value < 0 && (
                        <span
                          className="h-3 rounded-l-sm bg-(--chart-2)"
                          style={{ width: `${Math.max(width, 2)}%` }}
                        />
                      )}
                    </span>
                    <span className="flex">
                      {value > 0 && (
                        <span
                          className="h-3 rounded-r-sm bg-(--chart-4)"
                          style={{ width: `${Math.max(width, 2)}%` }}
                        />
                      )}
                    </span>
                  </span>
                  <span className="w-24 shrink-0 text-right whitespace-nowrap tabular-nums">
                    {signedAmount(row.change, currency)}
                  </span>
                  <span className="hidden w-20 shrink-0 justify-end sm:flex">
                    <ChangeChip value={row.percent} label={changeLabel(row.percent)} />
                  </span>
                </>
              );
              const box = "flex items-center gap-2 rounded-md px-1.5 py-1";
              return (
                <li key={categoryKey(row)} data-testid="change-row" title={tooltip}>
                  {href ? (
                    <Link
                      href={href}
                      className={cn(box, "hover:bg-muted/50")}
                      aria-label={`${name}: ${signedAmount(row.change, currency)}, ${changeLabel(row.percent)}. Open its invoices`}
                    >
                      {content}
                    </Link>
                  ) : (
                    <div className={box}>{content}</div>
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
