"use client";

import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { AXIS_TICK } from "@/lib/chart";
import { loanMoney, type Loan } from "@/lib/loans";
import { monthLabel } from "@/lib/overview";

/** A loan's payments per month (S-34.19), in AED when every payment has an AED amount, else in
 * the loan's currency. One series, so no legend; labels use the API's exact amounts. */
export function LoanPaymentsChart({ loan }: { loan: Loan }) {
  const inAed = loan.months.every((m) => m.amountAed !== null);
  const bars = loan.months.map((m) => ({
    month: monthLabel(`${m.month}-01`),
    value: Number(inAed ? m.amountAed : m.amount),
    label: loanMoney(loan, m.amount, m.amountAed),
  }));
  if (bars.length === 0) return null;
  return (
    <div className="h-40 w-full" data-testid="loan-chart">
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
            formatter={(_value, _name, item) => [(item.payload as { label: string }).label, "Paid"]}
          />
          <Bar
            dataKey="value"
            fill="var(--chart-2)"
            radius={[4, 4, 0, 0]}
            maxBarSize={40}
            isAnimationActive={false}
          />
        </BarChart>
      </ResponsiveContainer>
      <table className="sr-only">
        <caption>Paid per month{inAed ? ", in AED" : ""}</caption>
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
