"use client";

import { Bar, BarChart, ResponsiveContainer, Tooltip, XAxis } from "recharts";

import { cn } from "cn";

import { Panel } from "@/components/overview/panels";
import { shownAmount, chartValue, monthLabel } from "@/lib/overview";
import { formatMoney } from "@/lib/invoices";
import { visitsLabel, type Dining } from "@/lib/insights";

/**
 * Dining in Insights (S-23.1): spend on meals out, visits, the average bill, tips and service
 * charges, with the months as a small chart (S-34.17: compact, to fit the one-screen report).
 */
export function DiningPanel({ data, className }: { data: Dining; className?: string }) {
  const currency = data.displayCurrency;
  return (
    <Panel title="Dining" testId="dining" className={className}>
      {data.visits === 0 && Number(data.spend.aed) === 0 ? (
        <p className="text-sm text-muted-foreground">No meals out in this range.</p>
      ) : (
        <>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-2">
            <Stat
              label="Eating out"
              value={shownAmount(data.spend, currency)}
              testId="dining-spend"
              className="col-span-2"
            />
            <Stat label="Visits" value={String(data.visits)} testId="dining-visits" />
            <Stat
              label="Average bill"
              value={data.average ? shownAmount(data.average, currency) : formatMoney(null, null)}
              testId="dining-average"
            />
            <div className="col-span-2 text-xs" data-testid="dining-extras">
              <dt className="sr-only">Tips and service charges</dt>
              <dd className="flex flex-wrap gap-x-4 text-muted-foreground tabular-nums">
                <span>
                  Tips{" "}
                  <span className="font-semibold text-foreground">
                    {shownAmount(data.tips, currency)}
                  </span>
                </span>
                <span>
                  Service{" "}
                  <span className="font-semibold text-foreground">
                    {shownAmount(data.serviceCharges, currency)}
                  </span>
                </span>
              </dd>
            </div>
          </dl>
          <DiningMonths data={data} />
        </>
      )}
    </Panel>
  );
}

function Stat({
  label,
  value,
  testId,
  className,
}: {
  label: string;
  value: string;
  testId: string;
  className?: string;
}) {
  return (
    <div className={cn("min-w-0", className)} data-testid={testId}>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="truncate font-semibold tabular-nums">{value}</dd>
    </div>
  );
}

/** Monthly dining spend as bars; the tooltip adds visits and the average bill. */
function DiningMonths({ data }: { data: Dining }) {
  const currency = data.displayCurrency;
  const points = data.months.map((m) => ({
    month: monthLabel(m.month),
    value: chartValue(m.spend, currency),
    label: shownAmount(m.spend, currency),
    detail: m.average
      ? `${visitsLabel(m.visits)} · ${shownAmount(m.average, currency)} average`
      : visitsLabel(m.visits),
  }));
  return (
    <div className="min-h-14 w-full flex-1" data-testid="dining-months">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={points} margin={{ top: 4, right: 0, bottom: 0, left: 0 }}>
          <XAxis dataKey="month" hide />
          <Tooltip
            cursor={{ fill: "var(--muted)" }}
            formatter={(_value, _name, item) => {
              const point = item.payload as { label: string; detail: string };
              return [`${point.label} (${point.detail})`, "Dining"];
            }}
          />
          <Bar
            dataKey="value"
            fill="var(--chart-2)"
            radius={[4, 4, 0, 0]}
            maxBarSize={24}
            isAnimationActive={false}
          />
        </BarChart>
      </ResponsiveContainer>
      <table className="sr-only">
        <caption>Dining by month</caption>
        <tbody>
          {points.map((p) => (
            <tr key={p.month}>
              <th scope="row">{p.month}</th>
              <td>{p.label}</td>
              <td>{p.detail}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
