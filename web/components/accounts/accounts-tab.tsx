"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ChevronDown, Landmark } from "lucide-react";
import { cn } from "cn";

import { AccountDetail, DueCard } from "@/components/accounts/account-detail";
import { MergeAccount } from "@/components/accounts/merge-account";
import { buttonVariants } from "@/components/ui/button";
import {
  ACCOUNTS_PATH,
  accountDetail,
  accountName,
  parseAccounts,
  typeLabel,
  type Account,
} from "@/lib/accounts";
import {
  SUMMARY_PATH,
  parseSummaries,
  todayIso,
  type AccountSummary,
} from "@/lib/accounts-summary";
import { callApi } from "@/lib/api";
import { formatInvoiceDate, formatMoney } from "@/lib/invoices";
import {
  COVERAGE_PATH,
  STATUS_LABELS,
  gapLabel,
  monthLabel,
  parseCoverage,
  type AccountCoverage,
  type CoverageMonth,
} from "@/lib/coverage";
import { LOANS_HREF } from "@/lib/loans";
import { TRANSACTIONS_HREF } from "@/lib/transactions";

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

/** One account or card: its headline figures and card due, and its details when opened. */
function AccountCard({
  account,
  accounts,
  summary,
  coverage,
  open,
  onToggle,
  onMerged,
  today,
}: {
  account: Account;
  accounts: Account[];
  summary: AccountSummary | undefined;
  coverage: AccountCoverage | undefined;
  open: boolean;
  onToggle: () => void;
  onMerged: (kept: Account) => void;
  today: string;
}) {
  const detailId = `account-${account.id}-detail`;
  const merge = <MergeAccount account={account} accounts={accounts} onMerged={onMerged} />;
  return (
    <li
      id={account.id}
      className="flex scroll-mt-20 flex-col gap-3 rounded-xl border p-4"
      data-testid="account"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1">
          <p className="truncate font-medium">{accountName(account)}</p>
          <p className="truncate text-sm text-muted-foreground">
            {account.bank} · {typeLabel(account.type)}
          </p>
          <p className="text-sm tabular-nums">{accountDetail(account)}</p>
        </div>
        {summary && (
          <dl className="grid grid-cols-2 gap-x-6 text-right text-sm" data-testid="account-spend">
            <dt className="text-xs text-muted-foreground">This month</dt>
            <dt className="text-xs text-muted-foreground">Last 12 months</dt>
            <dd className="font-medium tabular-nums">{formatMoney(summary.thisMonthAed, "AED")}</dd>
            <dd className="font-medium tabular-nums">{formatMoney(summary.spendAed, "AED")}</dd>
          </dl>
        )}
      </div>
      {summary?.cardDue && <DueCard due={summary.cardDue} today={today} />}
      {summary ? (
        <>
          <button
            type="button"
            onClick={onToggle}
            aria-expanded={open}
            aria-controls={detailId}
            className="flex items-center gap-1 self-start text-sm text-muted-foreground hover:text-foreground"
          >
            {open ? "Hide details" : "Show details"}
            <ChevronDown
              className={cn("size-4 transition-transform", open && "rotate-180")}
              aria-hidden
            />
          </button>
          {open && (
            <div id={detailId} className="flex flex-col gap-4">
              <AccountDetail
                summary={summary}
                currency={account.currency}
                isCreditCard={account.type === "credit_card"}
                coverage={<CoverageStrip coverage={coverage} />}
              />
              {merge}
            </div>
          )}
        </>
      ) : (
        <>
          <CoverageStrip coverage={coverage} />
          {merge}
        </>
      )}
    </li>
  );
}

/**
 * The Accounts and statements tab (S-24.1, S-29.2). Each active account or card shows its spend
 * this month and in the last 12 months and, for a card, the latest statement's payment due. Its
 * details: balance trend (not for credit cards), income and spend per month, fees and interest,
 * money moved between the user's own accounts, and the months its statements cover with the gaps
 * (S-25.5), and "Merge into another account" (S-34.18). "Loans" opens the loans found in the
 * statements (S-34.19). `/accounts?account=<id>` (the due-date
 * reminder's link) opens that account. Never shown during "view as".
 */
export function AccountsTab() {
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [coverage, setCoverage] = useState<Map<string, AccountCoverage>>(new Map());
  const [summaries, setSummaries] = useState<Map<string, AccountSummary>>(new Map());
  const [range, setRange] = useState<{ from: string; to: string } | null>(null);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [merged, setMerged] = useState<Account | null>(null);
  const [loads, setLoads] = useState(0);
  const reload = useCallback(() => setLoads((n) => n + 1), []);

  useEffect(() => {
    let live = true;
    void Promise.all([
      callApi<unknown>("GET", ACCOUNTS_PATH),
      callApi<unknown>("GET", COVERAGE_PATH),
      callApi<unknown>("GET", SUMMARY_PATH),
    ]).then(([result, covered, summed]) => {
      if (!live) return;
      if (!result.ok) return setError(result.message);
      setError(null);
      setAccounts(parseAccounts(result.data).filter((a) => a.status === "active"));
      // Coverage and figures are extra: without them the accounts still show.
      if (covered.ok) {
        setCoverage(new Map(parseCoverage(covered.data).map((c) => [c.accountId, c])));
      }
      if (summed.ok) {
        const parsed = parseSummaries(summed.data);
        setSummaries(new Map(parsed.accounts.map((a) => [a.accountId, a])));
        setRange({ from: parsed.dateFrom, to: parsed.dateTo });
      }
    });
    return () => {
      live = false;
    };
  }, [loads]);

  // `?account=<id>` (the due-date reminder's link) opens that account and brings it into view,
  // also when the tab is already open. Opened while rendering, when the link changes.
  const target = useSearchParams().get("account");
  const [openedFor, setOpenedFor] = useState<string | null>(null);
  if (target && target !== openedFor) {
    setOpenedFor(target);
    setOpen((now) => new Set(now).add(target));
  }
  // After a merge the notice is at the top of the list, often out of view (on a phone above all).
  useEffect(() => {
    if (merged) document.getElementById("merged-notice")?.scrollIntoView({ block: "start" });
  }, [merged]);

  useEffect(() => {
    if (accounts && target) document.getElementById(target)?.scrollIntoView({ block: "start" });
  }, [accounts, target]);

  function toggle(id: string) {
    setOpen((now) => {
      const next = new Set(now);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  const today = todayIso();

  return (
    <div className="flex max-w-4xl flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Accounts and statements</h1>
        <div className="flex flex-wrap gap-2">
          <Link
            href={TRANSACTIONS_HREF}
            className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
          >
            Transactions
          </Link>
          <Link
            href={LOANS_HREF}
            className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
          >
            Loans
          </Link>
          <Link
            href="/settings#accounts"
            className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
          >
            Manage accounts
          </Link>
        </div>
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
        <>
          {merged && (
            <p
              id="merged-notice"
              role="status"
              className="scroll-mt-20 rounded-lg border bg-muted/40 px-3 py-2 text-sm"
              data-testid="merged-notice"
            >
              Merged into {accountName(merged)}. To rename it or change its type,{" "}
              <Link
                href={`/settings?edit=${merged.id}#accounts`}
                className="underline underline-offset-4"
              >
                edit it in Settings
              </Link>
              .
            </p>
          )}
          {range && (
            <p className="text-sm text-muted-foreground" data-testid="accounts-range">
              Figures for {formatInvoiceDate(range.from)} – {formatInvoiceDate(range.to)}, in AED
            </p>
          )}
          <ul aria-label="Accounts" className="flex flex-col gap-3">
            {accounts.map((a) => (
              <AccountCard
                key={a.id}
                account={a}
                accounts={accounts}
                summary={summaries.get(a.id)}
                coverage={coverage.get(a.id)}
                open={open.has(a.id)}
                onToggle={() => toggle(a.id)}
                onMerged={(kept) => {
                  setMerged(kept);
                  setOpen((now) => new Set(now).add(kept.id));
                  reload();
                }}
                today={today}
              />
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
