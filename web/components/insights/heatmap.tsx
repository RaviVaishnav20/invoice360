import Link from "next/link";
import { cn } from "cn";

import { Panel } from "@/components/overview/panels";
import { MONTH_PARTS, behindHref, slotLabel, slotSelector, type BehindContext } from "@/lib/behind";
import { heatLevel, heatTakeaway, purchasesLabel, type Changes } from "@/lib/insights";
import { shownAmount } from "@/lib/overview";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
// Nothing spent, then four shades of the primary colour (dark on light, light on dark).
const LEVELS = [
  "bg-muted",
  "bg-primary/15",
  "bg-primary/35",
  "bg-primary/60",
  "bg-primary/85",
] as const;

/**
 * When the money goes (S-34.17): spend in the range by weekday and part of the month, darker for
 * more. A cell opens the invoices (or bank and card rows) behind it.
 */
export function HeatmapPanel({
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
  const cells = new Map(data.cells.map((c) => [`${c.weekday}:${c.part}`, c]));
  const max = data.cells.reduce((m, c) => (Number(c.spend.aed) > Number(m) ? c.spend.aed : m), "0");
  const takeaway = heatTakeaway(data.cells, currency);
  return (
    <Panel title="When you spend" testId="heatmap" className={className}>
      {takeaway && (
        <p className="-mt-1 text-xs text-muted-foreground" data-testid="heatmap-takeaway">
          {takeaway}
        </p>
      )}
      <table className="w-full table-fixed border-separate border-spacing-1 text-xs">
        <thead>
          <tr>
            <th className="w-9" />
            {MONTH_PARTS.map((days) => (
              <th
                key={days}
                scope="col"
                className="font-normal text-muted-foreground"
                title={`Days ${days} of the month`}
              >
                {days}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {DAYS.map((day, i) => (
            <tr key={day}>
              <th scope="row" className="text-left font-normal text-muted-foreground">
                {day}
              </th>
              {MONTH_PARTS.map((_, j) => {
                const cell = cells.get(`${i + 1}:${j + 1}`);
                const label = slotLabel(i + 1, j + 1) ?? "";
                const level = cell ? heatLevel(cell.spend.aed, max) : 0;
                const text = cell
                  ? `${label}: ${shownAmount(cell.spend, currency)}, ${purchasesLabel(cell.purchases)}`
                  : label;
                const href =
                  cell && level > 0
                    ? behindHref(slotSelector(i + 1, j + 1), cell, context, viewing)
                    : null;
                const box = cn("block h-6 w-full rounded-sm", LEVELS[level]);
                return (
                  <td key={j} className="p-0" data-testid="heat-cell" data-level={level}>
                    {href ? (
                      <Link
                        href={href}
                        className={cn(
                          box,
                          "outline-offset-1 hover:outline-2 hover:outline-foreground/40",
                        )}
                        title={text}
                        aria-label={`${text}. Open them`}
                      />
                    ) : (
                      <span className={box} title={text} aria-label={text} role="img" />
                    )}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  );
}
