// A bank or card statement on its review screen (S-25.3): its printed totals, the balance checks
// and every row, with the forms to fix a misread value. Each save runs the checks again.

import type { Account } from "@/lib/accounts";
import { formatDay } from "@/lib/fx-rates";
import { formatMoney } from "@/lib/invoices";

export type RowCheck = "ok" | "failed" | "none";

export type StatementRow = {
  id: string;
  rowNo: number;
  pageNo: number;
  /** The page its amount is printed on: a later one when a page break split the row. */
  amountPageNo: number;
  date: string | null;
  description: string | null;
  debit: string | null;
  credit: string | null;
  balance: string | null;
  /** The balance worked out from the row before, when there is one. */
  expectedBalance: string | null;
  amountAed: string | null;
  check: RowCheck | null;
  /** Already printed on an earlier statement of the account (S-25.5): shown, never counted. */
  duplicate: boolean;
  /** An instalment plan row (S-25.6): linked to its purchase, purchase not found, or the credit
   * booking the purchase into the plan. */
  instalment: "linked" | "not_found" | "booking" | null;
  instalmentNo: number | null;
  instalmentsTotal: number | null;
  /** One side of a charge and its reversal (S-25.6): neither is counted. */
  reversal: "reverses" | "reversed" | null;
  /** Charged in another currency (S-25.6), as printed. */
  foreignAmount: string | null;
  foreignCurrency: string | null;
  bankFxRate: string | null;
  fxFee: string | null;
  /** Whether the row counts (as spending, a refund or income): false when it is left out. */
  counted: boolean;
  /** The merchant read from the description (S-26.1), and where: null when it names none. */
  merchant: string | null;
  merchantLocation: string | null;
  merchantCity: string | null;
  merchantCountry: string | null;
  /** What it is and how it counts (S-26.2): null until worked out. `category` is "Parent > Child". */
  txnType: TxnType | null;
  category: string | null;
  spendStatus: SpendStatus | null;
  excludedReason: string | null;
  /** One side of a pair of the user's own accounts (S-27.1, S-27.2), and across currencies what
   * the move cost in AED: spend under "Bank and transfer fees". */
  transferKind: TransferKind | null;
  transferCostAed: string | null;
  /** Invoices it pays (S-28.2): linked to one or more, or the engine suggests one. */
  payment: "linked" | "suggested" | null;
};

export type TransferKind = "own_transfer" | "card_payment" | "cross_currency" | "exchange_house";

const TRANSFER_KINDS: ReadonlySet<string> = new Set([
  "own_transfer",
  "card_payment",
  "cross_currency",
  "exchange_house",
]);

export const TXN_TYPE_LABELS = {
  purchase: "Purchase",
  refund: "Refund",
  own_transfer: "Own transfer",
  card_payment: "Card payment",
  salary: "Salary",
  income_other: "Income",
  interest: "Interest",
  fee: "Bank fee",
  cash_withdrawal: "Cash withdrawal",
  wallet_topup: "Wallet top-up",
  instalment: "Instalment",
  investment: "Investment",
  sent_to_others: "Sent to others",
  loan_disbursal: "Loan received",
  loan_payment: "Loan payment",
} as const;

export type TxnType = keyof typeof TXN_TYPE_LABELS;
export type SpendStatus = "spend" | "refund" | "income" | "excluded";

const isTxnType = (value: unknown): value is TxnType =>
  typeof value === "string" && Object.hasOwn(TXN_TYPE_LABELS, value);
const spendStatus = (value: unknown): SpendStatus | null =>
  value === "spend" || value === "refund" || value === "income" || value === "excluded"
    ? value
    : null;

export type RowTag = { key: string; label: string; title: string };

export type TotalCheck = {
  name: string;
  printed: string | null;
  expected: string | null;
  ok: boolean;
};

export type Statement = {
  id: string;
  documentId: string;
  documentStatus: string;
  editable: boolean;
  /** The account the statement is of. */
  accountId: string | null;
  accountLabel: string | null;
  accountType: "bank_account" | "credit_card";
  currency: string | null;
  periodStart: string | null;
  periodEnd: string | null;
  totals: Record<HeaderField, string | null>;
  checkStatus: RowCheck | null;
  checks: TotalCheck[];
  /** Each page: its printed totals' check, and how it was read (S-34.24). */
  pages: { pageNo: number; check: string; readFrom: ReadFrom }[];
  rows: StatementRow[];
  /** Probable own transfers on this statement (S-27.3), in row order. */
  transferPrompts: TransferPrompt[];
};

/** A debit that looks like a transfer to the user's own account, with no other side yet
 * (S-27.3). `ask`: the account isn't in the app ("Add it?"); `waiting`: it is, and its statement
 * isn't uploaded yet (`accountLabel` names it). */
export type TransferPrompt = {
  id: string;
  transactionId: string;
  bank: string | null;
  last4: string | null;
  state: "ask" | "waiting";
  /** Waiting: the user's account it went to (S-34.8). */
  accountId: string | null;
  accountLabel: string | null;
};

export const HEADER_FIELDS = [
  "opening_balance",
  "closing_balance",
  "previous_balance",
  "total_due",
  "purchases",
  "payments",
  "fees_and_interest",
  "total_debits",
  "total_credits",
] as const;
export type HeaderField = (typeof HEADER_FIELDS)[number];

export const HEADER_LABELS: Record<HeaderField, string> = {
  opening_balance: "Opening balance",
  closing_balance: "Closing balance",
  previous_balance: "Previous balance",
  total_due: "Total due",
  purchases: "Purchases",
  payments: "Payments and refunds",
  fees_and_interest: "Fees and interest",
  total_debits: "Total debits",
  total_credits: "Total credits",
};

/** The totals shown for each kind of statement, in the order the bank prints them. */
export function headerFieldsFor(accountType: Statement["accountType"]): HeaderField[] {
  return accountType === "credit_card"
    ? ["previous_balance", "purchases", "payments", "fees_and_interest", "total_due"]
    : ["opening_balance", "total_debits", "total_credits", "closing_balance"];
}

const record = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};
const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);
const int = (value: unknown, fallback: number): number =>
  typeof value === "number" && Number.isInteger(value) ? value : fallback;
const check = (value: unknown): RowCheck | null =>
  value === "ok" || value === "failed" || value === "none" ? value : null;

function parseRow(value: unknown): StatementRow | null {
  const r = record(value);
  const id = text(r.id);
  if (!id || typeof r.row_no !== "number") return null;
  const pageNo = int(r.page_no, 1);
  return {
    id,
    rowNo: r.row_no,
    pageNo,
    amountPageNo: int(r.amount_page_no, pageNo),
    date: text(r.date),
    description: text(r.description),
    debit: text(r.debit),
    credit: text(r.credit),
    balance: text(r.balance),
    expectedBalance: text(r.expected_balance),
    amountAed: text(r.amount_aed),
    check: check(r.check),
    duplicate: r.duplicate === true,
    instalment:
      r.instalment === "linked" || r.instalment === "not_found" || r.instalment === "booking"
        ? r.instalment
        : null,
    instalmentNo: typeof r.instalment_no === "number" ? r.instalment_no : null,
    instalmentsTotal: typeof r.instalments_total === "number" ? r.instalments_total : null,
    reversal: r.reversal === "reverses" || r.reversal === "reversed" ? r.reversal : null,
    foreignAmount: text(r.foreign_amount),
    foreignCurrency: text(r.foreign_currency),
    bankFxRate: text(r.bank_fx_rate),
    fxFee: text(r.fx_fee),
    counted: r.counted !== false,
    merchant: text(r.merchant),
    merchantLocation: text(r.merchant_location),
    merchantCity: text(r.merchant_city),
    merchantCountry: text(r.merchant_country),
    txnType: isTxnType(r.txn_type) ? r.txn_type : null,
    category: text(r.category),
    spendStatus: spendStatus(r.spend_status),
    excludedReason: text(r.excluded_reason),
    transferKind:
      typeof r.transfer_kind === "string" && TRANSFER_KINDS.has(r.transfer_kind)
        ? (r.transfer_kind as TransferKind)
        : null,
    transferCostAed: text(r.transfer_cost_aed),
    payment: r.payment === "linked" || r.payment === "suggested" ? r.payment : null,
  };
}

// Types whose category is their merchant's, shown next to the type.
const MERCHANT_TYPES: ReadonlySet<TxnType> = new Set(["purchase", "refund", "wallet_topup"]);

const EXCLUDED_TITLES: Record<string, string> = {
  own_transfer: "Money moved between your own accounts, so it isn't counted",
  card_payment: "Pays off a card whose purchases are counted, so it isn't counted",
  investment: "Savings and investments are shown apart, not counted as spending",
  probable_own_transfer:
    "Looks like a transfer to your own account: not counted until you say whose it is",
  payee: "Sent to a payee you don't count as spending",
  loan: "Loans are shown on the Loans page, not counted as spending or income",
};

/** The tag naming what a row is, "Purchase · Groceries", and how it counts in its title. Null
 * until its type is known, and for an instalment (its own tag says so). */
export function typeTag(row: StatementRow): RowTag | null {
  if (!row.txnType || row.instalment) return null;
  const category = row.category && MERCHANT_TYPES.has(row.txnType) ? ` · ${row.category}` : "";
  const title =
    row.spendStatus === "spend"
      ? `Counted as spending${row.category ? ` under ${row.category}` : ""}`
      : row.spendStatus === "refund"
        ? "Money back: takes spending down"
        : row.spendStatus === "income"
          ? "Income, not counted as spending"
          : row.spendStatus === "excluded"
            ? (EXCLUDED_TITLES[row.excludedReason ?? ""] ?? "Not counted")
            : "";
  const check = row.excludedReason === "probable_own_transfer" ? " (to check)" : "";
  return { key: "type", label: `${TXN_TYPE_LABELS[row.txnType]}${category}${check}`, title };
}

/** Where the merchant is, for the line under its name: "Mall of the Emirates, Dubai". The
 * country code shows only when no city was read. */
export function merchantPlace(row: StatementRow): string | null {
  const parts = [row.merchantLocation, row.merchantCity].filter((p): p is string => !!p);
  if (!row.merchantCity && row.merchantCountry) parts.push(row.merchantCountry);
  return parts.length ? parts.join(", ") : null;
}

/** Trim a printed rate's trailing zeros: "3.672500000000" → "3.6725". */
function shortRate(rate: string): string {
  return rate.includes(".") ? rate.replace(/0+$/, "").replace(/\.$/, "") : rate;
}

/** The tags shown under a row's description: what it is, why it isn't counted, or how it was
 * charged. */
export function rowTags(row: StatementRow): RowTag[] {
  const tags: RowTag[] = [];
  const kind = typeTag(row);
  if (kind) tags.push(kind);
  if (row.duplicate) {
    tags.push({
      key: "duplicate",
      label: "Duplicate",
      title: "Already on an earlier statement of this account, so it's counted there",
    });
  }
  const part =
    row.instalmentNo !== null && row.instalmentsTotal !== null
      ? ` ${row.instalmentNo}/${row.instalmentsTotal}`
      : "";
  if (row.instalment === "linked") {
    tags.push({
      key: "instalment",
      label: `Instalment${part}`,
      title: "Pays off a purchase that's counted in full, so it isn't counted",
    });
  } else if (row.instalment === "not_found") {
    tags.push({
      key: "instalment",
      label: `Instalment${part}, purchase not found`,
      title: "Counted until the statement with the original purchase is added",
    });
  } else if (row.instalment === "booking") {
    tags.push({
      key: "instalment",
      label: "Plan booking",
      title: "Moves a purchase into an instalment plan. The purchase is counted, not this",
    });
  }
  if (row.reversal === "reverses") {
    tags.push({ key: "reversal", label: "Reversal", title: "Cancels a charge: neither counts" });
  } else if (row.reversal === "reversed") {
    tags.push({
      key: "reversal",
      label: "Reversed",
      title: "Cancelled by a reversal: neither counts",
    });
  }
  if (row.transferCostAed && Number(row.transferCostAed) > 0) {
    tags.push({
      key: "transfer-cost",
      label: `Transfer cost ${formatMoney(row.transferCostAed, "AED")}`,
      title:
        row.transferKind === "exchange_house"
          ? "Lost to the exchange house's rate and charges: counted under Bank and transfer fees"
          : "Lost to the exchange rate and charges: counted under Bank and transfer fees",
    });
  }
  if (row.payment === "linked") {
    tags.push({ key: "payment", label: "Invoice linked", title: "Pays an invoice you have" });
  } else if (row.payment === "suggested") {
    tags.push({
      key: "payment",
      label: "Invoice suggested",
      title: "An invoice may match this payment: open its payments to check",
    });
  }
  if (row.foreignAmount && row.foreignCurrency) {
    const rate = row.bankFxRate ? ` @ ${shortRate(row.bankFxRate)}` : "";
    const fee = row.fxFee ? `, fee ${formatMoney(row.fxFee, null)}` : "";
    tags.push({
      key: "foreign",
      label: `${formatMoney(row.foreignAmount, row.foreignCurrency)}${rate}${fee}`,
      title: `Charged in ${row.foreignCurrency} at the bank's rate`,
    });
  }
  return tags;
}

/** `GET /statements/{id}` → Statement, or null when the body isn't one. */
export function parseStatement(body: unknown): Statement | null {
  const b = record(body);
  const id = text(b.id);
  const documentId = text(b.document_id);
  if (!id || !documentId) return null;
  const totals = Object.fromEntries(HEADER_FIELDS.map((f) => [f, text(b[f])])) as Record<
    HeaderField,
    string | null
  >;
  return {
    id,
    documentId,
    documentStatus: text(b.document_status) ?? "processed",
    editable: b.editable === true,
    accountId: text(b.account_id),
    accountLabel: text(b.account_label),
    accountType: b.account_type === "credit_card" ? "credit_card" : "bank_account",
    currency: text(b.currency),
    periodStart: text(b.period_start),
    periodEnd: text(b.period_end),
    totals,
    checkStatus: check(b.check_status),
    checks: (Array.isArray(b.checks) ? b.checks : []).flatMap((c: unknown): TotalCheck[] => {
      const r = record(c);
      const name = text(r.name);
      return name
        ? [{ name, printed: text(r.printed), expected: text(r.expected), ok: r.ok === true }]
        : [];
    }),
    pages: (Array.isArray(b.pages) ? b.pages : []).flatMap((p: unknown) => {
      const r = record(p);
      return typeof r.page_no === "number"
        ? [{ pageNo: r.page_no, check: text(r.check) ?? "none", readFrom: readFrom(r.read_from) }]
        : [];
    }),
    rows: (Array.isArray(b.transactions) ? b.transactions : []).flatMap((r: unknown) => {
      const row = parseRow(r);
      return row ? [row] : [];
    }),
    transferPrompts: (Array.isArray(b.transfer_prompts) ? b.transfer_prompts : []).flatMap(
      (p: unknown): TransferPrompt[] => {
        const r = record(p);
        const id = text(r.id);
        const transactionId = text(r.transaction_id);
        if (!id || !transactionId) return [];
        return [
          {
            id,
            transactionId,
            bank: text(r.bank),
            last4: text(r.last4),
            state: r.state === "waiting" ? "waiting" : "ask",
            accountId: text(r.account_id),
            accountLabel: text(r.account_label),
          },
        ];
      },
    ),
  };
}

/** The other account as the description names it: "HDFC Bank ••7788", "an account ••7788",
 * "HDFC Bank", or null when it names neither. */
export function promptAccount(p: TransferPrompt): string | null {
  const number = p.last4 ? `••${p.last4}` : "";
  if (p.bank) return number ? `${p.bank} ${number}` : p.bank;
  return number ? `an account ${number}` : null;
}

/** The prompt's question: "Looks like a transfer to your own account (HDFC Bank ••7788). Add it?",
 * "… (HDFC Bank). Which one?" when the description doesn't name it enough to add it (S-34.8).
 * Waiting: "Looks like a transfer to your ADCB savings account ••7788. Upload its statement…" */
export function promptQuestion(p: TransferPrompt): string {
  if (p.state === "waiting") {
    return `Looks like a transfer to your ${p.accountLabel ?? "own account"}. Upload its statement to match it.`;
  }
  const account = promptAccount(p);
  const ask = canAddAccount(p) ? "Add it?" : "Which one?";
  return `Looks like a transfer to your own account${account ? ` (${account})` : ""}. ${ask}`;
}

/** "Yes" can add the account only when the description names its bank and last 4 digits. */
export const canAddAccount = (p: TransferPrompt): boolean =>
  p.state === "ask" && p.bank !== null && p.last4 !== null;

const folded = (s: string | null) => (s ?? "").trim().toLowerCase();

/** The accounts "Which account?" offers (S-34.8): the user's active ones other than the
 * statement's own, those of the bank the description names first ("HDFC" names "HDFC Bank"), then
 * by bank and name. */
export function pickableAccounts(
  accounts: Account[],
  prompt: TransferPrompt,
  statementAccountId: string | null,
): Account[] {
  const bank = folded(prompt.bank);
  const named = (a: Account) =>
    bank !== "" && (folded(a.bank).includes(bank) || bank.includes(folded(a.bank))) ? 0 : 1;
  const name = (a: Account) => `${a.bank} ${a.nickname ?? ""} ${a.last4 ?? ""}`;
  return accounts
    .filter((a) => a.status === "active" && a.id !== statementAccountId)
    .sort((a, b) => named(a) - named(b) || name(a).localeCompare(name(b)));
}

const CHECK_LABELS: Record<string, string> = {
  closing_balance: "Opening + credits − debits = closing balance",
  total_due: "Previous balance + charges − credits = total due",
  total_due_summary: "Previous balance + purchases − payments + fees = total due",
  total_debits: "Rows' debits = total debits",
  total_credits: "Rows' credits = total credits",
};

/** What a statement-level check compares, in words. */
export function checkLabel(name: string): string {
  const page = /^page_(\d+)$/.exec(name);
  if (page) return `Page ${page[1]} totals match its rows`;
  return CHECK_LABELS[name] ?? name;
}

/** One line under a failed check: what was printed and what the rows give. */
export function checkDetail(c: TotalCheck, currency: string | null): string | null {
  if (c.ok || c.expected === null) return null;
  return `Printed ${formatMoney(c.printed, currency)}, rows give ${formatMoney(c.expected, currency)}`;
}

/** The statement's summary line: what failed, or that every check passed. */
/** How a statement page was read (S-34.24): from its text, from its image, or from its text and
 * then its image because the text didn't add up. */
export type ReadFrom = "text" | "image" | "text_then_image";

function readFrom(value: unknown): ReadFrom {
  return value === "text" || value === "text_then_image" ? value : "image";
}

function pageList(numbers: number[]): string {
  if (numbers.length === 1) return `page ${numbers[0]}`;
  return `pages ${numbers.slice(0, -1).join(", ")} and ${numbers[numbers.length - 1]}`;
}

/** Above this many, the pages read from their image are counted, not listed. */
const LISTED_PAGES = 6;

/**
 * Which pages were read from their text and which from their image, when any was read from its
 * text (S-34.24); null when every page was read from its image, as before text-first reading.
 */
export function readFromLine(pages: Statement["pages"]): string | null {
  const fromText = pages.filter((p) => p.readFrom === "text").length;
  if (fromText === 0 && !pages.some((p) => p.readFrom === "text_then_image")) return null;
  const fromImage = pages.filter((p) => p.readFrom !== "text").map((p) => p.pageNo);
  if (fromText === 0) return "Read from the page images: the text didn't add up.";
  if (fromImage.length === 0) {
    return fromText === 1 ? "Read from its text." : `Read from text: all ${fromText} pages.`;
  }
  const images =
    fromImage.length > LISTED_PAGES
      ? `${fromImage.length} pages from their image`
      : `${pageList(fromImage)} from ${fromImage.length === 1 ? "its" : "their"} image`;
  return `Read from text: ${fromText} of ${pages.length} pages; ${images}.`;
}

export function checkSummary(s: Statement): string {
  const rows = s.rows.filter((r) => r.check === "failed").length;
  const totals = s.checks.some((c) => !c.ok);
  if (!rows && !totals) {
    return s.checkStatus === "ok"
      ? "Every balance adds up."
      : "This statement prints no balances to check.";
  }
  const parts = [...(rows ? [`${rows} row${rows === 1 ? "" : "s"}`] : [])];
  if (totals) parts.push("the totals");
  const sentence = parts.join(" and ");
  const verb = rows === 1 && !totals ? "doesn't" : "don't";
  return `${sentence[0].toUpperCase()}${sentence.slice(1)} ${verb} add up.`;
}

// --- Forms ---

export type RowForm = {
  date: string;
  description: string;
  debit: string;
  credit: string;
  balance: string;
};

export const rowForm = (r: StatementRow): RowForm => ({
  date: r.date ?? "",
  description: r.description ?? "",
  debit: r.debit ?? "",
  credit: r.credit ?? "",
  balance: r.balance ?? "",
});

const AMOUNT = /^-?\d+(\.\d{1,2})?$/;
const clean = (value: string) => value.trim().replace(/,/g, "");

/** Why the row can't be saved, or null when it can. */
export function rowFormError(f: RowForm): string | null {
  const debit = clean(f.debit);
  const credit = clean(f.credit);
  if (Boolean(debit) === Boolean(credit)) return "Give a debit or a credit.";
  const amount = debit || credit;
  if (!AMOUNT.test(amount) || Number(amount) <= 0) return "The amount must be more than 0.";
  if (clean(f.balance) && !AMOUNT.test(clean(f.balance))) return "The balance isn't a number.";
  return null;
}

const blankToNull = (value: string): string | null => clean(value) || null;

/** The body of `PUT /statements/{id}/transactions/{tid}`. */
export const toRowBody = (f: RowForm) => ({
  date: f.date || null,
  description: f.description.trim() || null,
  debit: blankToNull(f.debit),
  credit: blankToNull(f.credit),
  balance: blankToNull(f.balance),
});

export type HeaderForm = Record<HeaderField, string>;

export const headerForm = (s: Statement): HeaderForm =>
  Object.fromEntries(HEADER_FIELDS.map((f) => [f, s.totals[f] ?? ""])) as HeaderForm;

/** Why the totals can't be saved, or null when they can. */
export function headerFormError(f: HeaderForm): string | null {
  const bad = HEADER_FIELDS.find((name) => clean(f[name]) && !AMOUNT.test(clean(f[name])));
  return bad ? `${HEADER_LABELS[bad]} isn't a number.` : null;
}

/** The body of `PUT /statements/{id}`: every total, the ones not shown kept as they are. */
export const toHeaderBody = (f: HeaderForm) =>
  Object.fromEntries(HEADER_FIELDS.map((name) => [name, blankToNull(f[name])]));

export const isDirty = <T extends Record<string, string>>(form: T, saved: T): boolean =>
  Object.keys(saved).some((k) => clean(form[k]) !== clean(saved[k]));

/** The page of the statement read from a document, while it can be reviewed; null otherwise. */
export function statementHref(statementId: string | null, status: string): string | null {
  return statementId && (status === "processed" || status === "needs_review")
    ? `/statements/${encodeURIComponent(statementId)}`
    : null;
}

/** A row's date for the rows table: "14 Nov" when every row is in one year (the header shows it),
 * else "14 Nov 2026". */
export function rowDay(date: string | null, rows: StatementRow[]): string {
  if (!date) return "";
  const years = new Set(rows.flatMap((r) => (r.date ? [r.date.slice(0, 4)] : [])));
  const full = formatDay(date);
  return years.size === 1 ? full.replace(/ \d{4}$/, "") : full;
}
