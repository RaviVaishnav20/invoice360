"use client";

import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { AXIS_TICK } from "@/lib/chart";
import { chartValue, monthLabel, shownAmount, type Amount } from "@/lib/overview";

/** The 12-month spend line. Points are plotted as numbers; labels use the API's exact amounts. */
export function SpendTrend({
  trend,
  currency,
}: {
  trend: { month: string; amount: Amount }[];
  currency: string;
}) {
  const points = trend.map((p) => ({
    month: monthLabel(p.month),
    value: chartValue(p.amount, currency),
    label: shownAmount(p.amount, currency),
  }));
  return (
    <div className="h-56 w-full" data-testid="trend">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={points} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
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
            formatter={(_value, _name, item) => [
              (item.payload as { label: string }).label,
              "Spend",
            ]}
          />
          <Line
            type="monotone"
            dataKey="value"
            stroke="var(--chart-2)"
            strokeWidth={2}
            dot={{ r: 3 }}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
      <table className="sr-only">
        <caption>Monthly spend</caption>
        <tbody>
          {points.map((p) => (
            <tr key={p.month}>
              <th scope="row">{p.month}</th>
              <td>{p.label}</td>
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
