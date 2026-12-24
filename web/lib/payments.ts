// Payment links (S-28.2): the transactions paying an invoice, the invoices a transaction pays,
// the engine's suggestions and the "Link manually" search. Amounts stay decimal strings.

import { formatDay } from "@/lib/fx-rates";
import { formatInvoiceDate, formatMoney, formatTotal } from "@/lib/invoices";

export type Side = "invoice" | "txn";

export type InvoiceBrief = {
  id: string;
  merchant: string | null;
  date: string | null;
  invoiceNo: string | null;
  total: string | null;
  currency: string | null;
  totalAed: string | null;
  /** What its links leave unpaid, in its currency; null when a rate is missing. */
  remaining: string | null;
};

export type TxnBrief = {
  id: string;
  statementId: string;
  date: string | null;
  description: string | null;
  account: string | null;
  amount: string;
  currency: string | null;
  amountAed: string | null;
  remaining: string;
};

export type PaymentLink = {
  id: string;
  status: "auto" | "user" | "suggested";
  score: string;
  /** In the transaction's currency. */
  allocatedAmount: string;
  currency: string | null;
  invoice: InvoiceBrief;
  txn: TxnBrief;
};

export type Payments = {
  side: Side;
  /** The invoice or transaction the screen is about, as a brief of its kind. */
  invoice: InvoiceBrief | null;
  txn: TxnBrief | null;
  payable: boolean;
  /** A refund document, or a credit: its links are refunds, not payments. */
  refund: boolean;
  links: PaymentLink[];
  suggestions: PaymentLink[];
};

export type Candidate =
  | { side: "invoice"; invoice: InvoiceBrief; score: string | null }
  | { side: "txn"; txn: TxnBrief; score: string | null };

export const LINKS_PATH = "/payment-links";
export const linkPath = (id: string) => `${LINKS_PATH}/${encodeURIComponent(id)}`;

/** `GET` path of an invoice's or a transaction's payments. */
export function paymentsPath(side: Side, id: string): string {
  const base = side === "invoice" ? "/invoices" : "/transactions";
  return `${base}/${encodeURIComponent(id)}/payments`;
}

/** The "Link manually" search for the other side of `side` `id`. */
export function candidatesPath(side: Side, id: string, query: string): string {
  const params = new URLSearchParams({ [side === "invoice" ? "invoice_id" : "txn_id"]: id });
  const q = query.trim();
  if (q) params.set("q", q);
  return `${LINKS_PATH}/candidates?${params.toString()}`;
}

/** The body linking `side` `id` to the other side's `otherId`. */
export function linkBody(side: Side, id: string, otherId: string): Record<string, string> {
  return side === "invoice"
    ? { invoice_id: id, txn_id: otherId }
    : { invoice_id: otherId, txn_id: id };
}

// --- Parsing ---

type Json = Record<string, unknown>;

const obj = (v: unknown): Json => (v && typeof v === "object" ? (v as Json) : {});
const str = (v: unknown): string | null =>
  typeof v === "string" ? v : typeof v === "number" ? String(v) : null;
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);

function parseInvoice(v: unknown): InvoiceBrief | null {
  const b = obj(v);
  const id = str(b.id);
  if (!id) return null;
  return {
    id,
    merchant: str(b.merchant),
    date: str(b.date),
    invoiceNo: str(b.invoice_no),
    total: str(b.total),
    currency: str(b.currency),
    totalAed: str(b.total_aed),
    remaining: str(b.remaining),
  };
}

function parseTxn(v: unknown): TxnBrief | null {
  const b = obj(v);
  const id = str(b.id);
  const amount = str(b.amount);
  if (!id || !amount) return null;
  return {
    id,
    statementId: str(b.statement_id) ?? "",
    date: str(b.date),
    description: str(b.description),
    account: str(b.account),
    amount,
    currency: str(b.currency),
    amountAed: str(b.amount_aed),
    remaining: str(b.remaining) ?? "0",
  };
}

const STATUSES: readonly string[] = ["auto", "user", "suggested"];

export function parseLink(v: unknown): PaymentLink | null {
  const b = obj(v);
  const id = str(b.id);
  const status = str(b.status);
  const allocatedAmount = str(b.allocated_amount);
  const invoice = parseInvoice(b.invoice);
  const txn = parseTxn(b.txn);
  if (!id || !status || !STATUSES.includes(status) || !allocatedAmount || !invoice || !txn) {
    return null;
  }
  return {
    id,
    status: status as PaymentLink["status"],
    score: str(b.score) ?? "0",
    allocatedAmount,
    currency: str(b.currency),
    invoice,
    txn,
  };
}

const links = (v: unknown): PaymentLink[] =>
  list(v).flatMap((l) => {
    const parsed = parseLink(l);
    return parsed ? [parsed] : [];
  });

/** `GET /invoices/{id}/payments` or `GET /transactions/{id}/payments` → Payments. */
export function parsePayments(side: Side, body: unknown): Payments | null {
  const b = obj(body);
  const invoice = side === "invoice" ? parseInvoice(b.invoice) : null;
  const txn = side === "txn" ? parseTxn(b.txn) : null;
  if (!invoice && !txn) return null;
  return {
    side,
    invoice,
    txn,
    payable: b.payable === true,
    refund: b.refund === true,
    links: links(b.links),
    suggestions: links(b.suggestions),
  };
}

/** `GET /payment-links/candidates` → the other side's items, best first. */
export function parseCandidates(side: Side, body: unknown): Candidate[] {
  const b = obj(body);
  if (side === "invoice") {
    return list(b.transactions).flatMap((c): Candidate[] => {
      const txn = parseTxn(obj(c).txn);
      return txn ? [{ side: "txn", txn, score: str(obj(c).score) }] : [];
    });
  }
  return list(b.invoices).flatMap((c): Candidate[] => {
    const invoice = parseInvoice(obj(c).invoice);
    return invoice ? [{ side: "invoice", invoice, score: str(obj(c).score) }] : [];
  });
}

// --- Labels ---

/** "Amazon · 3 Nov 2026 · #INV-12". */
export function invoiceTitle(i: InvoiceBrief): string {
  const parts = [i.merchant ?? "Unknown merchant"];
  if (i.date) parts.push(formatDay(i.date));
  if (i.invoiceNo) parts.push(`#${i.invoiceNo}`);
  return parts.join(" · ");
}

/** "AMAZON.AE · 3 Nov 2026 · ENBD Visa ••4821". */
export function txnTitle(t: TxnBrief): string {
  const parts = [t.description ?? "Transaction"];
  if (t.date) parts.push(formatDay(t.date));
  if (t.account) parts.push(t.account);
  return parts.join(" · ");
}

export const invoiceAmount = (i: InvoiceBrief): string =>
  formatTotal(i.total, i.currency, i.totalAed);

export const txnAmount = (t: TxnBrief): string => formatTotal(t.amount, t.currency, t.amountAed);

const cents = (amount: string): number => Math.round(Number(amount) * 100);

/** What is left to link: on an invoice "AED 150.00 unpaid" or "Fully paid" (a refund: "not
 * refunded" or "Fully refunded"), on a transaction "AED 150.00 left" or "Fully linked";
 * "AED 5.00 over" past its total. Null when it can't be worked out (a rate is missing). */
export function leftLabel(
  side: Side,
  remaining: string | null,
  currency: string | null,
  refund = false,
): string | null {
  if (remaining === null) return null;
  const left = cents(remaining);
  const invoice = side === "invoice";
  if (left === 0) return invoice ? (refund ? "Fully refunded" : "Fully paid") : "Fully linked";
  if (left < 0) return `${formatMoney(remaining.replace(/^-/, ""), currency)} over`;
  const rest = invoice ? (refund ? "not refunded" : "unpaid") : "left";
  return `${formatMoney(remaining, currency)} ${rest}`;
}

/** The payments panel's heading: what pays an invoice, or what a refund went back to. */
export function paymentsHeading(side: Side, refund: boolean): string {
  if (side === "invoice") return refund ? "Refunded to" : "Paid with";
  return refund ? "Refund for" : "Invoices paid";
}

/** Whether the item has nothing left to link (within a cent). */
export const settled = (remaining: string | null): boolean =>
  remaining !== null && cents(remaining) <= 0;

/** A score of 0 to 1 as "92% match". */
export const matchLabel = (score: string | null): string | null =>
  score === null || Number(score) <= 0 ? null : `${Math.round(Number(score) * 100)}% match`;

/** The amount typed for a link: a positive number with at most 2 decimals, or an error. */
export function amountError(value: string): string | null {
  const v = value.trim().replace(/,/g, "");
  if (!/^\d+(\.\d{1,2})?$/.test(v)) return "Enter an amount like 150 or 150.50.";
  if (Number(v) <= 0) return "Enter an amount above zero.";
  return null;
}

export const amountBody = (value: string) => ({
  allocated_amount: value.trim().replace(/,/g, ""),
});

// --- "Paid with" (S-28.3) ---

/** One payment of an invoice: the account that paid and the day it was charged. */
export type PaidWith = { account: string; on: string | null };

/** The API's `paid_with` list; entries without an account are dropped. */
export function parsePaidWith(value: unknown): PaidWith[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((v: unknown) => {
    if (typeof v !== "object" || v === null) return [];
    const p = v as Record<string, unknown>;
    if (typeof p.account !== "string" || !p.account) return [];
    return [{ account: p.account, on: typeof p.on === "string" ? p.on : null }];
  });
}

/** "Travel card ••4821 on 3 Nov 2026", payments joined with "and"; null when nothing paid. */
export function paidWithLabel(paid: PaidWith[]): string | null {
  const parts = paid.map((p) => (p.on ? `${p.account} on ${formatInvoiceDate(p.on)}` : p.account));
  if (parts.length === 0) return null;
  if (parts.length === 1) return parts[0];
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

const PAYMENT_TYPES: Record<string, string> = {
  card: "Card",
  bank: "Bank",
  wallet: "Wallet",
  cash: "Cash",
};

/** The payment type an admin sees during "view as" (S-28.3): Card, Bank, Wallet or Cash. */
export function paymentTypeLabel(type: string | null): string | null {
  return (type && PAYMENT_TYPES[type]) ?? null;
}
