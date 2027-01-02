// The Accounts tab's figures and the Overview's "Paid from" (S-29.2): parsing
// `GET /accounts/summary` and `GET /accounts/paid-from`. Amounts stay decimal strings, never
// floats; every sum is worked out by the API.

import { parseRowCounts, type RowCounts } from "@/lib/behind";
import { formatMoney, formatOriginal } from "@/lib/invoices";
import { NO_EXCLUSIONS, appendExclusions, type Amount, type Exclusions } from "@/lib/overview";

export const SUMMARY_PATH = "/accounts/summary";

/** Days before a card's due date when it is shown as due soon, as the reminder is sent. */
export const DUE_SOON_DAYS = 3;

export type MonthFigures = { month: string; spendAed: string; incomeAed: string };

export type BalancePoint = {
  /** YYYY-MM */
  month: string;
  /** The day the balance was printed for */
  on: string;
  /** In the account's currency */
  balance: string;
  balanceAed: string | null;
};

export type CardDue = {
  statementId: string;
  statementDate: string | null;
  dueDate: string;
  currency: string;
  totalDue: string | null;
  totalDueAed: string | null;
  minimumDue: string | null;
  minimumDueAed: string | null;
  creditLimit: string | null;
  paid: string;
  isPaid: boolean;
};

export type Fees = { bankAed: string; interestAed: string; fxAed: string };

export type Moved = {
  accountId: string;
  name: string;
  sentAed: string;
  receivedAed: string;
  count: number;
  costAed: string;
};

export type AccountSummary = {
  accountId: string;
  spendAed: string;
  thisMonthAed: string;
  months: MonthFigures[];
  balances: BalancePoint[];
  cardDue: CardDue | null;
  fees: Fees;
  moved: Moved[];
};

export type AccountSummaries = { dateFrom: string; dateTo: string; accounts: AccountSummary[] };

export type PaidFromSlice = {
  /** An account's id, or "cash" or "unlinked" */
  key: string;
  name: string;
  accountType: string | null;
  amount: Amount;
} & RowCounts;

export type PaidFrom = { dateFrom: string; dateTo: string; items: PaidFromSlice[] };

type Json = Record<string, unknown>;

const obj = (v: unknown): Json => (v && typeof v === "object" ? (v as Json) : {});
const str = (v: unknown): string | null =>
  typeof v === "string" ? v : typeof v === "number" ? String(v) : null;
const money = (v: unknown): string => str(v) ?? "0.00";
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const count = (v: unknown): number =>
  typeof v === "number" && Number.isInteger(v) && v >= 0 ? v : 0;

function parseCardDue(value: unknown): CardDue | null {
  const r = obj(value);
  const statementId = str(r.statement_id);
  const dueDate = str(r.due_date);
  const currency = str(r.currency);
  if (!statementId || !dueDate || !currency) return null;
  return {
    statementId,
    statementDate: str(r.statement_date),
    dueDate,
    currency,
    totalDue: str(r.total_due),
    totalDueAed: str(r.total_due_aed),
    minimumDue: str(r.minimum_due),
    minimumDueAed: str(r.minimum_due_aed),
    creditLimit: str(r.credit_limit),
    paid: money(r.paid),
    isPaid: r.is_paid === true,
  };
}

function parseAccount(value: unknown): AccountSummary | null {
  const r = obj(value);
  const accountId = str(r.account_id);
  if (!accountId) return null;
  const fees = obj(r.fees);
  return {
    accountId,
    spendAed: money(r.spend_aed),
    thisMonthAed: money(r.this_month_aed),
    months: list(r.months).flatMap((m) => {
      const x = obj(m);
      const month = str(x.month);
      return month ? [{ month, spendAed: money(x.spend_aed), incomeAed: money(x.income_aed) }] : [];
    }),
    balances: list(r.balances).flatMap((b) => {
      const x = obj(b);
      const month = str(x.month);
      const on = str(x.on);
      const balance = str(x.balance);
      return month && on && balance ? [{ month, on, balance, balanceAed: str(x.balance_aed) }] : [];
    }),
    cardDue: r.card_due ? parseCardDue(r.card_due) : null,
    fees: {
      bankAed: money(fees.bank_aed),
      interestAed: money(fees.interest_aed),
      fxAed: money(fees.fx_aed),
    },
    moved: list(r.moved).flatMap((m) => {
      const x = obj(m);
      const id = str(x.account_id);
      if (!id) return [];
      return [
        {
          accountId: id,
          name: str(x.name) ?? "",
          sentAed: money(x.sent_aed),
          receivedAed: money(x.received_aed),
          count: count(x.count),
          costAed: money(x.cost_aed),
        },
      ];
    }),
  };
}

/** `GET /accounts/summary`; anything malformed is skipped. */
export function parseSummaries(body: unknown): AccountSummaries {
  const r = obj(body);
  return {
    dateFrom: str(r.date_from) ?? "",
    dateTo: str(r.date_to) ?? "",
    accounts: list(r.accounts)
      .map(parseAccount)
      .filter((a): a is AccountSummary => a !== null),
  };
}

/** `GET /accounts/paid-from`; anything malformed is skipped. */
export function parsePaidFrom(body: unknown): PaidFrom {
  const r = obj(body);
  return {
    dateFrom: str(r.date_from) ?? "",
    dateTo: str(r.date_to) ?? "",
    items: list(r.items).flatMap((item) => {
      const x = obj(item);
      const key = str(x.key);
      const name = str(x.name);
      const amount = obj(x.amount);
      const aed = str(amount.aed);
      if (!key || !name || aed === null) return [];
      return [
        {
          key,
          name,
          accountType: str(x.account_type),
          amount: { aed, display: str(amount.display) },
          ...parseRowCounts(x),
        },
      ];
    }),
  };
}

/** The Overview's filters, sent to `GET /accounts/paid-from`. */
export function paidFromPath(
  filters: { dateFrom: string; dateTo: string; country: string } & Partial<Exclusions>,
): string {
  const params = new URLSearchParams();
  if (filters.dateFrom) params.set("date_from", filters.dateFrom);
  if (filters.dateTo) params.set("date_to", filters.dateTo);
  if (filters.country) params.set("country", filters.country);
  appendExclusions(params, { ...NO_EXCLUSIONS, ...filters }); // the Overview's (S-34.4)
  const query = params.toString();
  return query ? `/accounts/paid-from?${query}` : "/accounts/paid-from";
}

/** AED first, the account's own currency next to it: "AED 1,848.00 · ₹42,000". */
export function aedFirst(amount: string | null, currency: string, aed: string | null): string {
  if (amount === null) return formatMoney(null, null); // the app's placeholder for no amount
  if (currency === "AED") return formatMoney(amount, "AED");
  if (aed === null) return formatOriginal(amount, currency);
  return `${formatMoney(aed, "AED")} · ${formatOriginal(amount, currency)}`;
}

/** Whole days from `today` to `day` (both YYYY-MM-DD); negative when it has passed. */
export function daysUntil(day: string, today: string): number {
  const at = (value: string) => {
    const [y, m, d] = value.split("-").map(Number);
    return Date.UTC(y, m - 1, d);
  };
  return Math.round((at(day) - at(today)) / 86_400_000);
}

/** How a card's payment stands: "Paid", "Due today", "Due in 3 days", "Overdue by 2 days". */
export function dueLabel(due: CardDue, today: string): string {
  if (due.isPaid) return "Paid";
  const left = daysUntil(due.dueDate, today);
  if (left === 0) return "Due today";
  if (left === 1) return "Due tomorrow";
  if (left > 1) return `Due in ${left} days`;
  return left === -1 ? "Overdue by 1 day" : `Overdue by ${-left} days`;
}

/**
 * Today on this device as YYYY-MM-DD: "Due tomorrow" turns over at the user's midnight, not UTC's
 * (S-36.10).
 */
export function todayIso(now: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** True when an account has any fee, interest or FX fee. */
export function hasFees(fees: Fees): boolean {
  return [fees.bankAed, fees.interestAed, fees.fxAed].some((v) => Number(v) !== 0);
}

/** True when every month's spend and income are zero. */
export function quietMonths(months: MonthFigures[]): boolean {
  return months.every((m) => Number(m.spendAed) === 0 && Number(m.incomeAed) === 0);
}
