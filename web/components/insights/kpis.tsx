import { ArrowDownRight, ArrowRight, ArrowUpRight } from "lucide-react";
import { cn } from "cn";

import { formatInvoiceDate } from "@/lib/invoices";
import { changeLabel, direction, noEarlierData, pointsLabel, type Changes } from "@/lib/insights";
import { shownAmount } from "@/lib/overview";

/** "Against 31 Oct 2026 – 30 Nov 2026: AED 160.00". */
function against(changes: Changes, before: string): string {
  const from = formatInvoiceDate(changes.beforeFrom);
  const to = formatInvoiceDate(changes.beforeTo);
  return `Against ${from} – ${to}: ${before}`;
}

/** A small "+12%" chip with an arrow; "New" when there was nothing before. */
export function ChangeChip({
  value,
  label,
  testId,
}: {
  value: string | null;
  label: string;
  testId?: string;
}) {
  const way = direction(value);
  const Icon = way === "up" ? ArrowUpRight : way === "down" ? ArrowDownRight : ArrowRight;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full px-2 py-1 label-text whitespace-nowrap tabular-nums",
        "bg-muted",
        way === "flat" ? "text-muted-foreground" : "text-foreground",
      )}
      data-testid={testId}
    >
      <Icon className="size-3" aria-hidden />
      {label}
    </span>
  );
}

function Tile({
  label,
  value,
  sub,
  change,
  changeText,
  tooltip,
  testId,
  alone = false,
}: {
  label: string;
  value: string;
  sub?: string | null;
  change: string | null;
  changeText: string;
  tooltip: string;
  testId: string;
  /** Nothing earlier to compare with: no chip, and no earlier figure in the tooltip. */
  alone?: boolean;
}) {
  return (
    <div
      className="rounded-xl border surface-card px-4 py-4"
      data-testid={testId}
      title={alone ? undefined : tooltip}
    >
      <p className="text-xs text-muted-foreground">{label}</p>
      <div className="mt-1 flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
        <p className="figure whitespace-nowrap">{value}</p>
        {!alone && <ChangeChip value={change} label={changeText} testId={`${testId}-change`} />}
      </div>
      {sub && <p className="text-xs text-muted-foreground tabular-nums">{sub}</p>}
    </div>
  );
}

/**
 * The headline row of Insights (S-34.17): spend, purchases, the average purchase and dining's
 * share, each against the period of the same length before. The earlier figure is in the tooltip.
 * With no spending before, the tiles show no change at all; the page says so once (S-35.6).
 */
export function KpiTiles({ data }: { data: Changes }) {
  const currency = data.displayCurrency;
  const { now, before, change } = data;
  const aed = (shown: string, inAed: string) => (shown !== inAed ? inAed : null);
  const share = (value: string | null) => (value === null ? "-" : `${Number(value)}%`);
  // Nothing in either period: nothing changed, rather than "New".
  const empty = now.purchases === 0 && before.purchases === 0 && Number(now.spend.aed) === 0;
  const alone = noEarlierData(data);
  const chip = (value: string | null) =>
    empty
      ? { change: "0", changeText: "-", alone }
      : { change: value, changeText: changeLabel(value), alone };
  return (
    <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4" data-testid="kpis">
      <Tile
        label="Spent"
        value={shownAmount(now.spend, currency)}
        sub={aed(shownAmount(now.spend, currency), shownAmount(now.spend, "AED"))}
        {...chip(change.spend)}
        tooltip={against(data, shownAmount(before.spend, currency))}
        testId="kpi-spend"
      />
      <Tile
        label="Purchases"
        value={String(now.purchases)}
        {...chip(change.purchases)}
        tooltip={against(data, String(before.purchases))}
        testId="kpi-purchases"
      />
      <Tile
        label="Average purchase"
        value={now.average ? shownAmount(now.average, currency) : "-"}
        {...chip(change.average)}
        tooltip={against(data, before.average ? shownAmount(before.average, currency) : "-")}
        testId="kpi-average"
      />
      <Tile
        label="Dining share"
        value={share(now.diningShare)}
        sub={shownAmount(now.dining, currency)}
        alone={alone}
        change={change.diningShare ?? "0"}
        changeText={pointsLabel(change.diningShare) ?? "-"}
        tooltip={`Eating out, as a share of all spending. ${against(data, share(before.diningShare))}`}
        testId="kpi-dining"
      />
    </div>
  );
}
