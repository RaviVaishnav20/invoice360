"use client";

import type { ReactNode } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { cn } from "cn";

import { AXIS_TICK } from "@/lib/chart";
import {
  aedFirst,
  DUE_SOON_DAYS,
  daysUntil,
  dueLabel,
  hasFees,
  quietMonths,
  type AccountSummary,
  type CardDue,
} from "@/lib/accounts-summary";
import { formatInvoiceDate, formatMoney, formatOriginal } from "@/lib/invoices";
import { monthLabel } from "@/lib/overview";

const aed = (value: string) => formatMoney(value, "AED");

function compact(value: number): string {
  return new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(
    value,
  );
}

/** A small titled block inside an account's details. */
function Section({
  title,
  children,
  testId,
}: {
  title: string;
  children: ReactNode;
  testId?: string;
}) {
  return (
    <section className="flex flex-col gap-2" data-testid={testId}>
      <h3 className="field-label">{title}</h3>
      {children}
    </section>
  );
}

/** The card's latest statement: due date, total and minimum due, and whether it's paid. */
export function DueCard({ due, today }: { due: CardDue; today: string }) {
  const label = dueLabel(due, today);
  // From the reminder's window (3 days before) on, and when overdue.
  const urgent = !due.isPaid && daysUntil(due.dueDate, today) <= DUE_SOON_DAYS;
  return (
    <div className="flex flex-col gap-1 rounded-lg bg-muted/50 p-4 text-sm" data-testid="card-due">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span>
          Payment due <span className="font-semibold">{formatInvoiceDate(due.dueDate)}</span>
        </span>
        <span
          className={cn(
            "rounded-full px-2 py-1 label-text",
            due.isPaid
              ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200"
              : urgent
                ? "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200"
                : "bg-muted text-muted-foreground",
          )}
        >
          {label}
        </span>
      </div>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 tabular-nums">
        <dt className="text-muted-foreground">Total due</dt>
        <dd className="text-right">{aedFirst(due.totalDue, due.currency, due.totalDueAed)}</dd>
        <dt className="text-muted-foreground">Minimum</dt>
        <dd className="text-right">{aedFirst(due.minimumDue, due.currency, due.minimumDueAed)}</dd>
        {due.creditLimit !== null && (
          <>
            <dt className="text-muted-foreground">Credit limit</dt>
            <dd className="text-right">{formatOriginal(due.creditLimit, due.currency)}</dd>
          </>
        )}
      </dl>
    </div>
  );
}

/** The last printed balance of each month, in the account's currency. */
function BalanceTrend({ summary, currency }: { summary: AccountSummary; currency: string }) {
  const points = summary.balances.map((b) => ({
    month: monthLabel(`${b.month}-01`),
    value: Number(b.balance),
    label:
      currency === "AED"
        ? formatMoney(b.balance, "AED")
        : aedFirst(b.balance, currency, b.balanceAed),
    on: formatInvoiceDate(b.on),
  }));
  if (points.length === 0) {
    return <p className="text-sm text-muted-foreground">No balances printed in this range</p>;
  }
  const latest = points[points.length - 1];
  return (
    <div className="flex flex-col gap-1" data-testid="balance-trend">
      <p className="text-sm">
        <span className="font-semibold tabular-nums" data-testid="latest-balance">
          {latest.label}
        </span>{" "}
        <span className="text-muted-foreground">on {latest.on}</span>
      </p>
      <div className="h-36 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={points} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
            <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="var(--border)" />
            <XAxis
              dataKey="month"
              tick={AXIS_TICK}
              tickLine={false}
              axisLine={false}
              fontSize={12}
            />
            <YAxis
              tick={AXIS_TICK}
              tickLine={false}
              axisLine={false}
              fontSize={12}
              width={48}
              tickFormatter={(v: number) => compact(v)}
            />
            <Tooltip
              formatter={(_value, _name, item) => [
                (item.payload as { label: string }).label,
                "Balance",
              ]}
              labelFormatter={(_label, payload) =>
                (payload?.[0]?.payload as { on?: string } | undefined)?.on ?? ""
              }
            />
            <Line
              type="monotone"
              dataKey="value"
              stroke="var(--chart-2)"
              strokeWidth={2}
              dot={{ r: 3, fill: "var(--chart-2)" }}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
      <table className="sr-only">
        <caption>Balance at the end of each month</caption>
        <tbody>
          {points.map((p) => (
            <tr key={p.month}>
              <th scope="row">{p.on}</th>
              <td>{p.label}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Money in and money spent, month by month, in AED. */
function IncomeVsSpend({ summary }: { summary: AccountSummary }) {
  if (quietMonths(summary.months)) {
    return <p className="text-sm text-muted-foreground">Nothing in this range</p>;
  }
  const showIncome = summary.months.some((m) => Number(m.incomeAed) !== 0);
  const showSpend = summary.months.some((m) => Number(m.spendAed) !== 0);
  const points = summary.months.map((m) => ({
    month: monthLabel(`${m.month}-01`),
    income: Number(m.incomeAed),
    spend: Number(m.spendAed),
    incomeLabel: aed(m.incomeAed),
    spendLabel: aed(m.spendAed),
  }));
  return (
    <div className="h-44 w-full" data-testid="income-vs-spend">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={points} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="var(--border)" />
          <XAxis dataKey="month" tick={AXIS_TICK} tickLine={false} axisLine={false} fontSize={12} />
          <YAxis
            tick={AXIS_TICK}
            tickLine={false}
            axisLine={false}
            fontSize={12}
            width={48}
            tickFormatter={(v: number) => compact(v)}
          />
          <Tooltip
            formatter={(_value, name, item) => {
              const p = item.payload as { incomeLabel: string; spendLabel: string };
              return name === "Income" ? [p.incomeLabel, name] : [p.spendLabel, name];
            }}
          />
          <Legend iconType="circle" iconSize={8} wrapperStyle={{ fontSize: 12 }} />
          {showIncome && (
            <Bar
              dataKey="income"
              name="Income"
              fill="var(--chart-4)"
              maxBarSize={16}
              isAnimationActive={false}
            />
          )}
          {showSpend && (
            <Bar
              dataKey="spend"
              name="Spend"
              fill="var(--chart-2)"
              maxBarSize={16}
              isAnimationActive={false}
            />
          )}
        </BarChart>
      </ResponsiveContainer>
      <table className="sr-only">
        <caption>Income and spend per month</caption>
        <thead>
          <tr>
            <th scope="col">Month</th>
            <th scope="col">Income</th>
            <th scope="col">Spend</th>
          </tr>
        </thead>
        <tbody>
          {points.map((p) => (
            <tr key={p.month}>
              <th scope="row">{p.month}</th>
              <td>{p.incomeLabel}</td>
              <td>{p.spendLabel}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Bank fees, interest and FX fees paid in the range. */
function FeeList({ summary }: { summary: AccountSummary }) {
  if (!hasFees(summary.fees)) {
    return <p className="text-sm text-muted-foreground">No fees in this range</p>;
  }
  const rows = [
    ["Bank fees", summary.fees.bankAed],
    ["Interest", summary.fees.interestAed],
    ["FX fees", summary.fees.fxAed],
  ] as const;
  return (
    <dl
      className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 text-sm tabular-nums"
      data-testid="fees"
    >
      {rows.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="text-right">{aed(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Money moved to and from the user's other accounts (not spend). */
function MovedList({ summary }: { summary: AccountSummary }) {
  if (summary.moved.length === 0) {
    return <p className="text-sm text-muted-foreground">No transfers in this range</p>;
  }
  return (
    <ul className="flex flex-col gap-1 text-sm" data-testid="moved">
      {summary.moved.map((m) => (
        <li key={m.accountId} className="flex flex-wrap items-baseline justify-between gap-x-4">
          <span className="min-w-0 truncate">{m.name}</span>
          <span className="shrink-0 text-right tabular-nums">
            {Number(m.sentAed) !== 0 && <span>Sent {aed(m.sentAed)}</span>}
            {Number(m.sentAed) !== 0 && Number(m.receivedAed) !== 0 && " · "}
            {Number(m.receivedAed) !== 0 && <span>Received {aed(m.receivedAed)}</span>}
            {Number(m.costAed) !== 0 && (
              <span className="text-muted-foreground"> · cost {aed(m.costAed)}</span>
            )}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** Everything the Accounts tab knows about one account, shown when it is opened. */
export function AccountDetail({
  summary,
  currency,
  isCreditCard,
  coverage,
}: {
  summary: AccountSummary;
  currency: string;
  isCreditCard: boolean;
  coverage: ReactNode;
}) {
  return (
    <div className="grid gap-6 border-t pt-4 md:grid-cols-2" data-testid="account-detail">
      {!isCreditCard && (
        <Section title="Balance">
          <BalanceTrend summary={summary} currency={currency} />
        </Section>
      )}
      <Section title="Income and spend">
        <IncomeVsSpend summary={summary} />
      </Section>
      <Section title="Fees and interest">
        <FeeList summary={summary} />
      </Section>
      <Section title="Moved between your accounts">
        <MovedList summary={summary} />
      </Section>
      <Section title="Statements">{coverage}</Section>
    </div>
  );
}
