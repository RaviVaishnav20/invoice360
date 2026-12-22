"use client";

import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { NumberCard, Panel } from "@/components/overview/panels";
import { shownAmount, chartValue, monthLabel } from "@/lib/overview";
import { formatMoney } from "@/lib/invoices";
import { visitsLabel, type Dining } from "@/lib/insights";

/**
 * Dining in Insights (S-23.1): spend on meals out, visits, the average bill, tips and service
 * charges, and the same month by month.
 */
export function DiningPanel({ data }: { data: Dining }) {
  const currency = data.displayCurrency;
  return (
    <Panel title="Dining" testId="dining">
      {data.visits === 0 && Number(data.spend.aed) === 0 ? (
        <p className="text-sm text-muted-foreground">No meals out in this range.</p>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <NumberCard
              label="Spent eating out"
              value={data.spend}
              currency={currency}
              testId="dining-spend"
            />
            <div className="rounded-xl border p-4" data-testid="dining-visits">
              <p className="text-xs text-muted-foreground">Visits</p>
              <p className="mt-1 text-xl font-semibold tabular-nums sm:text-2xl">{data.visits}</p>
            </div>
            {data.average ? (
              <NumberCard
                label="Average bill"
                value={data.average}
                currency={currency}
                testId="dining-average"
              />
            ) : (
              <div className="rounded-xl border p-4" data-testid="dining-average">
                <p className="text-xs text-muted-foreground">Average bill</p>
                <p className="mt-1 text-xl font-semibold sm:text-2xl">{formatMoney(null, null)}</p>
              </div>
            )}
            <div className="rounded-xl border p-4" data-testid="dining-extras">
              <p className="text-xs text-muted-foreground">Tips and service charges</p>
              <dl className="mt-1 flex flex-col gap-0.5 text-sm">
                <div className="flex items-baseline justify-between gap-2">
                  <dt className="text-muted-foreground">Tips</dt>
                  <dd className="font-medium tabular-nums" data-testid="dining-tips">
                    {shownAmount(data.tips, currency)}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-2">
                  <dt className="text-muted-foreground">Service</dt>
                  <dd className="font-medium tabular-nums" data-testid="dining-service">
                    {shownAmount(data.serviceCharges, currency)}
                  </dd>
                </div>
              </dl>
            </div>
          </div>
          <DiningMonths data={data} />
        </>
      )}
    </Panel>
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
    <div className="h-56 w-full" data-testid="dining-months">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={points} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="var(--border)" />
          <XAxis dataKey="month" tickLine={false} axisLine={false} fontSize={12} />
          <YAxis
            tickLine={false}
            axisLine={false}
            fontSize={12}
            width={56}
            tickFormatter={(v: number) => compact(v)}
          />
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
            maxBarSize={48}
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

function compact(value: number): string {
  return new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(
    value,
  );
}
