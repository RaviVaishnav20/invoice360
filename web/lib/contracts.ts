// A service contract (S-21.4): its terms as read from the document, the form to fix them, and how
// they read. A contract is never spending; it gives a subscription its commitment period.

import { formatDay } from "@/lib/fx-rates";
import { formatTotal } from "@/lib/invoices";

export type Contract = {
  id: string;
  documentId: string;
  documentStatus: string;
  provider: string | null;
  service: string | null;
  plan: string | null;
  fee: string | null;
  currency: string | null;
  feePeriod: string | null;
  feeAed: string | null;
  startDate: string | null;
  minTermMonths: number | null;
  endDate: string | null;
  /** Worked out from the start date and the term, not printed. */
  endDateEstimated: boolean;
  noticeDays: number | null;
  /** The last day to give notice, for a contract that renews on its own. */
  noticeBy: string | null;
  autoRenews: boolean | null;
  earlyTerminationFee: string | null;
  accountLast4: string | null;
  reviewed: boolean;
};

export const SERVICES: ReadonlyArray<readonly [string, string]> = [
  ["mobile", "Mobile"],
  ["internet", "Home internet"],
  ["tv", "TV"],
  ["bundle", "Bundle"],
  ["gym", "Gym"],
  ["other", "Other"],
];

export const FEE_PERIODS: ReadonlyArray<readonly [string, string]> = [
  ["monthly", "Monthly"],
  ["quarterly", "Quarterly"],
  ["yearly", "Yearly"],
  ["other", "Other"],
];

const PER: Record<string, string> = { monthly: "month", quarterly: "quarter", yearly: "year" };

const record = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};
const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);
const int = (value: unknown): number | null =>
  typeof value === "number" && Number.isInteger(value) ? value : null;
const bool = (value: unknown): boolean | null => (typeof value === "boolean" ? value : null);

/** `GET /contracts/{id}` → Contract, or null when the body isn't one. */
export function parseContract(body: unknown): Contract | null {
  const b = record(body);
  const id = text(b.id);
  const documentId = text(b.document_id);
  if (!id || !documentId) return null;
  return {
    id,
    documentId,
    documentStatus: text(b.document_status) ?? "processed",
    provider: text(b.provider),
    service: text(b.service),
    plan: text(b.plan),
    fee: text(b.fee),
    currency: text(b.currency),
    feePeriod: text(b.fee_period),
    feeAed: text(b.fee_aed),
    startDate: text(b.start_date),
    minTermMonths: int(b.min_term_months),
    endDate: text(b.end_date),
    endDateEstimated: b.end_date_estimated === true,
    noticeDays: int(b.notice_days),
    noticeBy: text(b.notice_by),
    autoRenews: bool(b.auto_renews),
    earlyTerminationFee: text(b.early_termination_fee),
    accountLast4: text(b.account_last4),
    reviewed: b.reviewed === true,
  };
}

/** The contract's title: provider, else "Contract". */
export const contractTitle = (c: Pick<Contract, "provider">): string => c.provider ?? "Contract";

/** "AED 389.00 a month" (AED first, the original next to it). */
export function formatFee(c: Pick<Contract, "fee" | "currency" | "feeAed" | "feePeriod">): string {
  if (c.fee === null) return "Fee not found";
  const amount = formatTotal(c.fee, c.currency, c.feeAed);
  const per = c.feePeriod ? PER[c.feePeriod] : undefined;
  return per ? `${amount} a ${per}` : amount;
}

/** "Contract until 14 Dec 2027", or null without an end date. */
export function contractUntil(endsOn: string | null): string | null {
  return endsOn ? `Contract until ${formatDay(endsOn)}` : null;
}

/** "12 months", "1 month", "No minimum term". */
export function formatTerm(months: number | null): string {
  if (months === null) return "Not found";
  if (months === 0) return "No minimum term";
  return `${months} ${months === 1 ? "month" : "months"}`;
}

// --- The form ---

export const FORM_FIELDS = [
  "provider",
  "service",
  "plan",
  "fee",
  "currency",
  "fee_period",
  "start_date",
  "min_term_months",
  "end_date",
  "notice_days",
  "auto_renews",
  "early_termination_fee",
  "account_last4",
] as const;

export type FormField = (typeof FORM_FIELDS)[number];
/** Every value as the input holds it; "" is empty. `auto_renews` is "yes", "no" or "". */
export type ContractForm = Record<FormField, string>;

export const FIELD_LABELS: Record<FormField, string> = {
  provider: "Provider",
  service: "Service",
  plan: "Plan",
  fee: "Fee",
  currency: "Currency",
  fee_period: "Charged",
  start_date: "Start date",
  min_term_months: "Minimum term (months)",
  end_date: "Term ends",
  notice_days: "Notice (days)",
  auto_renews: "Renews on its own",
  early_termination_fee: "Early termination fee",
  account_last4: "Account (last 4)",
};

const str = (value: string | number | null): string => (value === null ? "" : String(value));

export function formFromContract(c: Contract): ContractForm {
  return {
    provider: str(c.provider),
    service: str(c.service),
    plan: str(c.plan),
    fee: str(c.fee),
    currency: str(c.currency),
    fee_period: str(c.feePeriod),
    start_date: str(c.startDate),
    min_term_months: str(c.minTermMonths),
    end_date: str(c.endDate),
    notice_days: str(c.noticeDays),
    auto_renews: c.autoRenews === null ? "" : c.autoRenews ? "yes" : "no",
    early_termination_fee: str(c.earlyTerminationFee),
    account_last4: str(c.accountLast4),
  };
}

export function isDirty(form: ContractForm, saved: ContractForm): boolean {
  return FORM_FIELDS.some((field) => form[field].trim() !== saved[field].trim());
}

const orNull = (value: string): string | null => value.trim() || null;
const intOrNull = (value: string): number | string | null => {
  const v = value.trim();
  if (!v) return null;
  return /^\d+$/.test(v) ? Number(v) : v; // the API names a value that isn't a whole number
};

/** The `PUT /contracts/{id}` body: every field, empty ones as null. */
export function toEditBody(form: ContractForm): Record<string, unknown> {
  return {
    provider: orNull(form.provider),
    service: orNull(form.service),
    plan: orNull(form.plan),
    fee: orNull(form.fee),
    currency: orNull(form.currency)?.toUpperCase() ?? null,
    fee_period: orNull(form.fee_period),
    start_date: orNull(form.start_date),
    min_term_months: intOrNull(form.min_term_months),
    end_date: orNull(form.end_date),
    notice_days: intOrNull(form.notice_days),
    auto_renews: form.auto_renews === "" ? null : form.auto_renews === "yes",
    early_termination_fee: orNull(form.early_termination_fee),
    account_last4: orNull(form.account_last4),
  };
}
