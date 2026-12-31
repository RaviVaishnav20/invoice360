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
import { formatInvoiceDate } from "@/lib/invoices";
import { chartValue, monthLabel, shownAmount } from "@/lib/overview";
import { perUnit, quantityLabel, storeLabel, type PricePoint } from "@/lib/recurring";

type Dot = {
  at: number;
  value: number;
  date: string;
  store: string;
  price: string;
  bought: string;
};

/** A product's price per unit over time (S-21.2): one dot per purchase, on a time axis so gaps
 * between purchases show. Dots are plotted as numbers; labels use the API's exact amounts. */
export function PriceChart({
  points,
  unit,
  currency,
}: {
  points: PricePoint[];
  unit: string;
  currency: string;
}) {
  const dots: Dot[] = points.map((p) => ({
    at: Date.parse(`${p.date}T00:00:00Z`),
    value: chartValue(p.unitPrice, currency),
    date: formatInvoiceDate(p.date),
    store: storeLabel(p.merchant),
    price: perUnit(shownAmount(p.unitPrice, currency), unit),
    bought: `${quantityLabel(p.quantity, unit)} for ${shownAmount(p.paid, currency)}`,
  }));
  return (
    <div className="h-64 w-full" data-testid="price-chart">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={dots} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="var(--border)" />
          <XAxis
            dataKey="at"
            type="number"
            scale="time"
            domain={["dataMin", "dataMax"]}
            tickFormatter={(v: number) => monthLabel(new Date(v).toISOString().slice(0, 10))}
            tick={AXIS_TICK}
            tickLine={false}
            axisLine={false}
            fontSize={12}
            minTickGap={24}
          />
          <YAxis
            tick={AXIS_TICK}
            tickLine={false}
            axisLine={false}
            fontSize={12}
            width={48}
            domain={["auto", "auto"]}
            tickFormatter={(v: number) => v.toFixed(2)}
          />
          <Tooltip
            content={({ active, payload }) => {
              const dot = active ? (payload?.[0]?.payload as Dot | undefined) : undefined;
              if (!dot) return null;
              return (
                <div className="rounded-md border surface-float px-4 py-2 text-xs">
                  <p className="font-semibold">{dot.price}</p>
                  <p className="text-muted-foreground">
                    {dot.store} · {dot.date}
                  </p>
                  <p className="text-muted-foreground">{dot.bought}</p>
                </div>
              );
            }}
          />
          <Line
            type="linear"
            dataKey="value"
            stroke="var(--chart-2)"
            strokeWidth={2}
            dot={{ r: 2.5, fill: "var(--chart-2)", strokeWidth: 0 }}
            activeDot={{ r: 4 }}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
      <table className="sr-only">
        <caption>Price per {unit === "pcs" ? "piece" : unit} over time</caption>
        <tbody>
          {dots.map((d, i) => (
            <tr key={`${d.at}-${i}`}>
              <th scope="row">{d.date}</th>
              <td>{d.store}</td>
              <td>{d.price}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
