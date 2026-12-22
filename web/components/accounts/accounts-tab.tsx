"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Landmark } from "lucide-react";
import { cn } from "cn";

import { buttonVariants } from "@/components/ui/button";
import {
  ACCOUNTS_PATH,
  accountDetail,
  accountName,
  parseAccounts,
  typeLabel,
  type Account,
} from "@/lib/accounts";
import { callApi } from "@/lib/api";
import {
  COVERAGE_PATH,
  STATUS_LABELS,
  gapLabel,
  monthLabel,
  parseCoverage,
  type AccountCoverage,
  type CoverageMonth,
} from "@/lib/coverage";

/** How many of the latest months the strip shows; the gaps list names every gap. */
const STRIP_MONTHS = 12;

const MONTH_COLOURS: Record<CoverageMonth["status"], string> = {
  covered: "bg-primary",
  partial: "bg-amber-400 dark:bg-amber-500",
  missing: "bg-destructive/25 ring-1 ring-inset ring-destructive/50",
};

/** The latest months of an account's statements, one cell each, and its gaps in words. */
function CoverageStrip({ coverage }: { coverage: AccountCoverage | undefined }) {
  if (!coverage || coverage.months.length === 0) {
    return <p className="text-sm text-muted-foreground">No statements yet</p>;
  }
  const shown = coverage.months.slice(-STRIP_MONTHS);
  return (
    <div className="flex flex-col gap-2" data-testid="coverage">
      <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>{monthLabel(shown[0].month)}</span>
        <span>{monthLabel(shown[shown.length - 1].month)}</span>
      </div>
      <ol aria-label="Statement months" className="flex gap-1">
        {shown.map((m) => (
          <li
            key={m.month}
            data-status={m.status}
            title={`${monthLabel(m.month)}: ${STATUS_LABELS[m.status].toLowerCase()}`}
            className={cn("h-3 min-w-0 flex-1 rounded-sm", MONTH_COLOURS[m.status])}
          >
            <span className="sr-only">
              {monthLabel(m.month)}: {STATUS_LABELS[m.status].toLowerCase()}
            </span>
          </li>
        ))}
      </ol>
      {coverage.gaps.length === 0 ? (
        <p className="text-sm text-muted-foreground">Every month covered</p>
      ) : (
        <ul aria-label="Gaps" className="flex flex-col gap-0.5 text-sm">
          {coverage.gaps.map((g) => (
            <li
              key={g.start}
              data-testid="coverage-gap"
              className={cn(
                g.status === "missing" ? "text-destructive" : "text-amber-700 dark:text-amber-300",
              )}
            >
              {gapLabel(g)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/**
 * The Accounts and statements tab (S-24.1). It lists the user's active accounts and cards, each
 * with the months its statements cover and the gaps (S-25.5); statements, balances and
 * transactions join it later in M6 (S-29.2). Never shown during "view as".
 */
export function AccountsTab() {
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [coverage, setCoverage] = useState<Map<string, AccountCoverage>>(new Map());
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void Promise.all([
      callApi<unknown>("GET", ACCOUNTS_PATH),
      callApi<unknown>("GET", COVERAGE_PATH),
    ]).then(([result, covered]) => {
      if (!live) return;
      if (!result.ok) return setError(result.message);
      setAccounts(parseAccounts(result.data).filter((a) => a.status === "active"));
      // Coverage is extra: without it the accounts still show.
      if (covered.ok) {
        setCoverage(new Map(parseCoverage(covered.data).map((c) => [c.accountId, c])));
      }
    });
    return () => {
      live = false;
    };
  }, []);

  return (
    <div className="flex max-w-3xl flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Accounts and statements</h1>
        <Link
          href="/settings#accounts"
          className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
        >
          Manage accounts
        </Link>
      </div>

      {error ? (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      ) : accounts === null ? (
        <div aria-busy="true" className="h-24 animate-pulse rounded-xl bg-muted" />
      ) : accounts.length === 0 ? (
        <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed p-10 text-center">
          <Landmark className="size-8 text-muted-foreground" aria-hidden />
          <p className="text-sm font-medium">No accounts yet</p>
          <p className="text-sm text-muted-foreground">
            Add your bank accounts and cards in{" "}
            <Link href="/settings#accounts" className="underline underline-offset-4">
              Settings
            </Link>
            .
          </p>
        </div>
      ) : (
        <ul aria-label="Accounts" className="grid gap-3 sm:grid-cols-2">
          {accounts.map((a) => (
            <li key={a.id} className="flex flex-col gap-3 rounded-xl border p-4">
              <div className="flex flex-col gap-1">
                <p className="truncate font-medium">{accountName(a)}</p>
                <p className="truncate text-sm text-muted-foreground">
                  {a.bank} · {typeLabel(a.type)}
                </p>
                <p className="text-sm tabular-nums">{accountDetail(a)}</p>
              </div>
              <CoverageStrip coverage={coverage.get(a.id)} />
            </li>
          ))}
        </ul>
      )}

      <p className="text-sm text-muted-foreground">
        Balances and transactions will show here soon.
      </p>
    </div>
  );
}
