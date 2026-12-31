"use client";

import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { AXIS_TICK } from "@/lib/chart";
import { chartValue, monthLabel, shownAmount, type Amount } from "@/lib/overview";

/** Spend per month on the things bought often, for the category the filter picks (S-34.16). One
 * series, so no legend; this month, still going, is lighter. Bars are plotted as numbers; labels
 * use the API's exact amounts. */
export function MonthlySpendChart({
  months,
  amounts,
  currency,
  title,
}: {
  months: string[]; // first of each month, oldest first; the last is this month
  amounts: Amount[];
  currency: string;
  title: string;
}) {
  const bars = months.map((month, n) => {
    const partial = n === months.length - 1;
    const amount = amounts[n] ?? { aed: "0.00", display: null };
    return {
      month: monthLabel(month),
      value: chartValue(amount, currency),
      label: shownAmount(amount, currency) + (partial ? " so far" : ""),
      partial,
    };
  });
  return (
    <div className="h-48 w-full" data-testid="monthly-chart">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={bars} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="var(--border)" />
          <XAxis dataKey="month" tick={AXIS_TICK} tickLine={false} axisLine={false} fontSize={12} />
          <YAxis
            tick={AXIS_TICK}
            tickLine={false}
            axisLine={false}
            fontSize={12}
            width={56}
            tickFormatter={(v: number) => compact(v)}
          />
          <Tooltip
            cursor={{ fill: "var(--muted)" }}
            formatter={(_value, _name, item) => [(item.payload as { label: string }).label, title]}
          />
          <Bar dataKey="value" radius={[4, 4, 0, 0]} maxBarSize={48} isAnimationActive={false}>
            {bars.map((b) => (
              <Cell key={b.month} fill="var(--chart-2)" fillOpacity={b.partial ? 0.4 : 1} />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
      <table className="sr-only">
        <caption>{title} per month</caption>
        <tbody>
          {bars.map((b) => (
            <tr key={b.month}>
              <th scope="row">{b.month}</th>
              <td>{b.label}</td>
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
