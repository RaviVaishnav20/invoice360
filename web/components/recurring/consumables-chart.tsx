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

import { chartValue, monthLabel, shownAmount } from "@/lib/overview";
import type { RecurringMonth } from "@/lib/recurring";

/** Monthly consumables spend as bars; this month, still going, is lighter. Bars are plotted as
 * numbers; labels use the API's exact amounts. */
export function ConsumablesChart({
  months,
  currency,
}: {
  months: RecurringMonth[];
  currency: string;
}) {
  const bars = months.map((m) => ({
    month: monthLabel(m.month),
    value: chartValue(m.amount, currency),
    label: shownAmount(m.amount, currency) + (m.partial ? " so far" : ""),
    partial: m.partial,
  }));
  return (
    <div className="h-56 w-full" data-testid="consumables-chart">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={bars} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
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
            formatter={(_value, _name, item) => [
              (item.payload as { label: string }).label,
              "Consumables",
            ]}
          />
          <Bar dataKey="value" radius={[4, 4, 0, 0]} isAnimationActive={false}>
            {bars.map((b) => (
              <Cell key={b.month} fill="var(--chart-2)" fillOpacity={b.partial ? 0.4 : 1} />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
      <table className="sr-only">
        <caption>Monthly consumables spend</caption>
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
