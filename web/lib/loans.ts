// Loans found in bank statements (S-34.19): the API's answer, read safely, and how each figure
// is shown (AED first, the original currency next to it).

import { formatInvoiceDate, formatTotal } from "@/lib/invoices";

export const LOANS_PATH = "/loans";
export const LOANS_HREF = "/accounts/loans";

export const LOAN_KINDS = ["personal", "car", "home", "other"] as const;
export type LoanKind = (typeof LOAN_KINDS)[number];
export const LOAN_KIND_LABELS: Record<LoanKind, string> = {
  personal: "Personal loan",
  car: "Car loan",
  home: "Home loan",
  other: "Loan",
};

export type LoanMonth = { month: string; amount: string; amountAed: string | null };

export type Loan = {
  id: string;
  lender: string;
  last4: string | null;
  kind: LoanKind;
  currency: string;
  startDate: string | null;
  amount: string | null;
  amountAed: string | null;
  monthlyPayment: string | null;
  monthlyPaymentAed: string | null;
  rate: string | null;
  status: "active" | "closed";
  closedOn: string | null;
  closedReason: "paid_off" | "final_row" | "user" | null;
  paid: string;
  paidAed: string | null;
  left: string | null;
  leftAed: string | null;
  payments: number;
  lastPayment: string | null;
  nextPayment: string | null;
  needsCheck: boolean;
  months: LoanMonth[];
};

const DECIMAL = /^-?\d+(\.\d+)?$/;
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

const text = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v : null);
const decimal = (v: unknown): string | null =>
  typeof v === "string" && DECIMAL.test(v) ? v : typeof v === "number" ? String(v) : null;
const day = (v: unknown): string | null => (typeof v === "string" && ISO_DATE.test(v) ? v : null);
const isKind = (v: unknown): v is LoanKind =>
  typeof v === "string" && (LOAN_KINDS as readonly string[]).includes(v);
const REASONS = ["paid_off", "final_row", "user"] as const;
const reason = (v: unknown): Loan["closedReason"] =>
  (REASONS as readonly unknown[]).includes(v) ? (v as Loan["closedReason"]) : null;

function parseMonth(raw: unknown): LoanMonth | null {
  const r = (raw ?? {}) as Record<string, unknown>;
  const month = typeof r.month === "string" && /^\d{4}-\d{2}$/.test(r.month) ? r.month : null;
  const amount = decimal(r.amount);
  if (!month || amount === null) return null;
  return { month, amount, amountAed: decimal(r.amount_aed) };
}

/** One loan from the API, or null when it isn't one. */
export function parseLoan(raw: unknown): Loan | null {
  const r = (raw ?? {}) as Record<string, unknown>;
  const id = text(r.id);
  const lender = text(r.lender);
  const currency =
    typeof r.currency === "string" && /^[A-Z]{3}$/.test(r.currency) ? r.currency : null;
  if (!id || !lender || !currency) return null;
  const last4 =
    typeof r.loan_last4 === "string" && /^\d{4}$/.test(r.loan_last4) ? r.loan_last4 : null;
  return {
    id,
    lender,
    last4,
    kind: isKind(r.kind) ? r.kind : "other",
    currency,
    startDate: day(r.start_date),
    amount: decimal(r.amount),
    amountAed: decimal(r.amount_aed),
    monthlyPayment: decimal(r.monthly_payment),
    monthlyPaymentAed: decimal(r.monthly_payment_aed),
    rate: decimal(r.rate),
    status: r.status === "closed" ? "closed" : "active",
    closedOn: day(r.closed_on),
    closedReason: reason(r.closed_reason),
    paid: decimal(r.paid) ?? "0.00",
    paidAed: decimal(r.paid_aed),
    left: decimal(r.left),
    leftAed: decimal(r.left_aed),
    payments: typeof r.payments === "number" && r.payments >= 0 ? r.payments : 0,
    lastPayment: day(r.last_payment),
    nextPayment: day(r.next_payment),
    needsCheck: r.needs_check === true,
    months: Array.isArray(r.months)
      ? r.months.map(parseMonth).filter((m): m is LoanMonth => m !== null)
      : [],
  };
}

export function parseLoans(raw: unknown): Loan[] {
  return Array.isArray(raw) ? raw.map(parseLoan).filter((l): l is Loan => l !== null) : [];
}

/**
 * The "Next payment" figure (S-35.6). The date is worked out from the last payment seen, so one
 * that has passed on an active loan isn't coming up: the payment just hasn't been seen yet.
 * `today` is the local date, YYYY-MM-DD.
 */
export function nextPaymentFigure(
  loan: Pick<Loan, "status" | "nextPayment">,
  today: string,
): { value: string; hint?: string } {
  const next = loan.nextPayment;
  if (!next) return { value: "Not known" };
  if (loan.status === "active" && next < today) {
    return { value: "Not seen yet", hint: `Was due ${formatInvoiceDate(next)}` };
  }
  return { value: formatInvoiceDate(next) };
}

/** Active loans, and closed ones, in the API's order. */
export function splitLoans(loans: Loan[]): { active: Loan[]; closed: Loan[] } {
  return {
    active: loans.filter((l) => l.status === "active"),
    closed: loans.filter((l) => l.status === "closed"),
  };
}

/** "Emirates NBD ••3210". */
export function loanName(loan: Pick<Loan, "lender" | "last4">): string {
  return loan.last4 ? `${loan.lender} ••${loan.last4}` : loan.lender;
}

/** An amount of the loan, AED first: "AED 2,300.00", "AED 2,288.00 · ₹52,000". */
export function loanMoney(
  loan: Pick<Loan, "currency">,
  amount: string | null,
  aed: string | null,
): string {
  if (amount === null) return "Not known";
  return formatTotal(amount, loan.currency, aed);
}

/** Why and when a closed loan closed: "Paid off · 10 Apr 2026". */
export function closedLine(loan: Pick<Loan, "closedReason" | "closedOn">): string {
  const why =
    loan.closedReason === "final_row"
      ? "Settled"
      : loan.closedReason === "user"
        ? "Marked closed"
        : "Paid off";
  return loan.closedOn ? `${why} · ${formatInvoiceDate(loan.closedOn)}` : why;
}

/** "No payment since Apr 2026" for the gap prompt. */
export function gapLine(loan: Pick<Loan, "lastPayment">): string {
  if (!loan.lastPayment) return "No payments found";
  const [year, month] = loan.lastPayment.split("-").map(Number);
  const label = new Date(Date.UTC(year, month - 1, 1)).toLocaleDateString("en-GB", {
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
  return `No payment since ${label}`;
}

/** What may be sent to PATCH /loans/{id}. */
export type LoanEdit = Partial<{
  lender: string;
  kind: LoanKind;
  amount: string | null;
  monthly_payment: string | null;
  rate: string | null;
  start_date: string | null;
  status: "active" | "closed";
  still_active: boolean;
}>;

export type LoanForm = {
  lender: string;
  kind: LoanKind;
  amount: string;
  monthlyPayment: string;
  rate: string;
  startDate: string;
};

/** The edit form, filled from the loan. */
export function loanForm(loan: Loan): LoanForm {
  return {
    lender: loan.lender,
    kind: loan.kind,
    amount: loan.amount ?? "",
    monthlyPayment: loan.monthlyPayment ?? "",
    rate: loan.rate ?? "",
    startDate: loan.startDate ?? "",
  };
}

const same = (a: string | null, b: string | null): boolean =>
  a === b || (a !== null && b !== null && Number(a) === Number(b));

/** The PATCH body for what the user changed in the form (only that: a field sent is kept as the
 * user's from then on). Blank amounts clear them; bad numbers are refused. */
export function editBody(
  loan: Loan,
  form: LoanForm,
): { ok: true; body: LoanEdit } | { ok: false; message: string } {
  const lender = form.lender.trim().replace(/\s+/g, " ");
  if (!lender) return { ok: false, message: "Enter the lender." };
  const number = (value: string): string | null | undefined => {
    const v = value.trim().replace(/,/g, "");
    if (!v) return null;
    return /^\d+(\.\d{1,2})?$/.test(v) && Number(v) > 0 ? v : undefined;
  };
  const amount = number(form.amount);
  const monthly = number(form.monthlyPayment);
  const rateText = form.rate.trim();
  const rate = rateText ? (/^\d{1,2}(\.\d{1,2})?$/.test(rateText) ? rateText : undefined) : null;
  if (amount === undefined) return { ok: false, message: "Enter the amount as a number." };
  if (monthly === undefined)
    return { ok: false, message: "Enter the monthly payment as a number." };
  if (rate === undefined) return { ok: false, message: "Enter the rate as a percent below 100." };
  const startDate = ISO_DATE.test(form.startDate) ? form.startDate : null;
  const body: LoanEdit = {};
  if (lender !== loan.lender) body.lender = lender;
  if (form.kind !== loan.kind) body.kind = form.kind;
  if (!same(amount, loan.amount)) body.amount = amount;
  if (!same(monthly, loan.monthlyPayment)) body.monthly_payment = monthly;
  if (!same(rate, loan.rate)) body.rate = rate;
  if (startDate !== loan.startDate) body.start_date = startDate;
  return { ok: true, body };
}
