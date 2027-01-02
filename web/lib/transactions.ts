// The transactions list and detail (S-29.3): filters in the URL, parsing `GET /transactions` and
// `GET /transactions/{id}`, and the words the screens use. Amounts stay decimal strings, never
// floats.

import { cleanSelector } from "@/lib/behind";
import {
  NO_EXCLUSIONS,
  appendExclusionParams,
  appendExclusions,
  exclusionsFromParams,
  hasExclusions,
  type Exclusions,
} from "@/lib/exclusions";
import { formatMoney, formatOriginal } from "@/lib/invoices";
import { nextSortState, setSortParams, sortFromParams, type SortState } from "@/lib/sort";
import { TXN_TYPE_LABELS, type SpendStatus, type TxnType } from "@/lib/statements";

export const TRANSACTIONS_HREF = "/accounts/transactions";
export const PAGE_SIZE = 50;

export const SPEND_STATUSES = ["spend", "refund", "income", "excluded"] as const;
export const SPEND_STATUS_LABELS: Record<SpendStatus, string> = {
  spend: "Spending",
  refund: "Refund",
  income: "Income",
  excluded: "Not counted",
};

export const MATCHES = ["linked", "suggested", "statement_only", "excluded"] as const;
export type Match = (typeof MATCHES)[number];
export const MATCH_LABELS: Record<Match, string> = {
  linked: "Linked to an invoice",
  suggested: "Invoice suggested",
  statement_only: "No invoice",
  excluded: "Not counted",
};

/** How a charge was paid, in plain words: "pos" reads "Card machine"; the rest are known acronyms. */
export function channelLabel(channel: string): string {
  return channel.toLowerCase() === "pos" ? "Card machine" : channel.toUpperCase();
}

/** The charges with a suggested invoice: the Overview's "may be counted twice" (REVIEW.md H5). */
export const DOUBLE_COUNTS_HREF = `${TRANSACTIONS_HREF}?match=suggested`;

/** Rows the Overview says are waiting (S-36.5): a purchase that may have paid a card, asked
 * about, or a row the app couldn't type yet, so not counted. */
export const WAITINGS = ["card_payment", "type"] as const;
export type Waiting = (typeof WAITINGS)[number];
export const WAITING_LABELS: Record<Waiting, string> = {
  card_payment: "May be card payments",
  type: "Not typed yet",
};
export const CARD_PAYMENTS_HREF = `${TRANSACTIONS_HREF}?waiting=card_payment`;
export const UNTYPED_HREF = `${TRANSACTIONS_HREF}?waiting=type`;

/** What the user may call a transaction: every type but an instalment, which only the app finds.
 * In the order the picker lists them. */
export const USER_TYPES = [
  "purchase",
  "refund",
  "sent_to_others",
  "own_transfer",
  "card_payment",
  "salary",
  "income_other",
  "interest",
  "investment",
  "fee",
  "cash_withdrawal",
  "wallet_topup",
  "loan_payment",
  "loan_disbursal",
] as const satisfies readonly TxnType[];
export type UserType = (typeof USER_TYPES)[number];

const MERCHANT_TYPES: ReadonlySet<string> = new Set([
  "purchase",
  "refund",
  "wallet_topup",
  "instalment",
]);

/** Whether a row of this type has a category (it may add to spend), as the API decides it. */
export function typeHasCategory(type: string | null, direction: string): boolean {
  if (!type) return false;
  if (MERCHANT_TYPES.has(type)) return true;
  if (type === "fee" || type === "cash_withdrawal" || type === "sent_to_others") return true;
  return type === "interest" && direction === "debit";
}

export const PAYEE_KINDS = ["friend", "family", "own", "merchant"] as const;
export type PayeeKind = (typeof PAYEE_KINDS)[number];
export const PAYEE_KIND_LABELS: Record<PayeeKind, string> = {
  friend: "A friend",
  family: "Family",
  own: "My own account",
  merchant: "A business",
};

const EXCLUDED_LABELS: Record<string, string> = {
  duplicate: "Repeats an earlier statement",
  reversal: "Reversed",
  instalment: "Instalment of a counted purchase",
  own_transfer: "Between your own accounts",
  card_payment: "Card bill payment",
  investment: "Savings and investments",
  probable_own_transfer: "Probably to your own account",
  payee: "Payee not counted",
  loan: "Loan, shown on Loans",
};

export const TRANSFER_KIND_LABELS: Record<string, string> = {
  own_transfer: "Own transfer",
  card_payment: "Card bill payment",
  cross_currency: "Own transfer across currencies",
};

// --- filters --------------------------------------------------------------------------------

export type TxnFilters = Exclusions & {
  accountId: string;
  dateFrom: string;
  dateTo: string;
  categoryId: string;
  spendStatus: string;
  match: string;
  /** What the rows wait for (`Waiting`, S-36.5); "" for any. */
  waiting: string;
  q: string;
  /** The Overview row the list shows the bank and card rows behind (S-34.9); "" for none. Then
   * the dates and country are the Overview's, and its exclusions apply. */
  behind: string;
  country: string; // the Overview's, with `behind`
  /** The column the list is sorted by (S-34.13); null: newest first. Sorted on the server, so
   * the whole list is in order and not only the page shown. */
  sort: SortState<TxnSortKey>;
  page: number;
};

export const TXN_SORT_KEYS = [
  "date",
  "merchant",
  "account",
  "type",
  "category",
  "amount",
  "invoice",
] as const;
export type TxnSortKey = (typeof TXN_SORT_KEYS)[number];

export const DEFAULT_FILTERS: TxnFilters = {
  ...NO_EXCLUSIONS,
  behind: "",
  country: "",
  accountId: "",
  dateFrom: "",
  dateTo: "",
  categoryId: "",
  spendStatus: "",
  match: "",
  waiting: "",
  q: "",
  sort: null,
  page: 1,
};

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
const KEYS: [keyof Omit<TxnFilters, "page" | "sort" | keyof Exclusions>, string, string][] = [
  // filter, page URL key, API key
  ["accountId", "account", "account_id"],
  ["dateFrom", "from", "date_from"],
  ["dateTo", "to", "date_to"],
  ["categoryId", "category", "category_id"],
  ["spendStatus", "status", "spend_status"],
  ["match", "match", "match"],
  ["waiting", "waiting", "waiting"],
  ["q", "q", "q"],
  ["behind", "behind", "behind"],
  ["country", "country", "country"],
];

/** Filters from the page URL; anything missing or invalid takes its default. */
export function filtersFromParams(params: URLSearchParams): TxnFilters {
  const value = (key: string) => (params.get(key) ?? "").trim();
  const date = (key: string) => (ISO_DATE.test(value(key)) ? value(key) : "");
  const one = (key: string, allowed: readonly string[]) =>
    allowed.includes(value(key)) ? value(key) : "";
  const page = Number.parseInt(params.get("page") ?? "", 10);
  const behind = cleanSelector(params.get("behind"));
  return {
    // The Overview's exclusions and country only go with the row they were carried with.
    ...(behind ? exclusionsFromParams(params) : NO_EXCLUSIONS),
    behind,
    country: behind ? value("country").toUpperCase() : "",
    accountId: value("account"),
    dateFrom: date("from"),
    dateTo: date("to"),
    categoryId: value("category"),
    spendStatus: one("status", SPEND_STATUSES),
    match: one("match", MATCHES),
    waiting: one("waiting", WAITINGS),
    q: params.get("q") ?? "",
    sort: sortFromParams(params, TXN_SORT_KEYS),
    page: Number.isFinite(page) && page > 1 ? page : 1,
  };
}

/** The page URL's query for `filters`, defaults left out. */
export function filtersToParams(filters: TxnFilters): URLSearchParams {
  const params = new URLSearchParams();
  for (const [key, urlKey] of KEYS) {
    const value = filters[key].trim();
    if (value) params.set(urlKey, value);
  }
  if (filters.behind) appendExclusionParams(params, filters);
  setSortParams(params, filters.sort);
  if (filters.page > 1) params.set("page", String(filters.page));
  return params;
}

/** The `GET /transactions` path for `filters`. */
export function listPath(filters: TxnFilters): string {
  const params = new URLSearchParams();
  for (const [key, , apiKey] of KEYS) {
    const value = filters[key].trim();
    if (value) params.set(apiKey, value);
  }
  if (filters.behind) appendExclusions(params, filters);
  setSortParams(params, filters.sort);
  params.set("limit", String(PAGE_SIZE));
  params.set("offset", String((filters.page - 1) * PAGE_SIZE));
  return `/transactions?${params.toString()}`;
}

export function isFiltered(filters: TxnFilters): boolean {
  return KEYS.some(([key]) => filters[key].trim() !== "") || hasExclusions(filters);
}

/** Clearing the Overview row's chip: the row, and the country and exclusions carried with it. */
export function withoutBehind(filters: TxnFilters): TxnFilters {
  return withFilter(filters, { ...NO_EXCLUSIONS, behind: "", country: "" });
}

/** A filter change goes back to page 1. */
export function withFilter(filters: TxnFilters, change: Partial<TxnFilters>): TxnFilters {
  return { ...filters, page: 1, ...change };
}

/** A click on a column header (S-34.13): ascending, then descending, then newest first again;
 * always from page 1. */
export function withSort(filters: TxnFilters, key: TxnSortKey): TxnFilters {
  return withFilter(filters, { sort: nextSortState(filters.sort, key) });
}

export function pageCount(total: number): number {
  return Math.max(1, Math.ceil(total / PAGE_SIZE));
}

/** The detail page's link, carrying the list's query (`from`) so "Back" returns to the same
 * filtered list, as the invoice detail does. */
export function detailHref(id: string, listQuery: string): string {
  const path = `${TRANSACTIONS_HREF}/${encodeURIComponent(id)}`;
  return listQuery ? `${path}?${new URLSearchParams({ from: listQuery })}` : path;
}

/** The list to go back to: the `from` query, kept to the list's own filters. */
export function backHref(from: string | null): string {
  const query = filtersToParams(filtersFromParams(new URLSearchParams(from ?? ""))).toString();
  return query ? `${TRANSACTIONS_HREF}?${query}` : TRANSACTIONS_HREF;
}

// --- parsing --------------------------------------------------------------------------------

const record = (value: unknown): Record<string, unknown> =>
  value !== null && typeof value === "object" ? (value as Record<string, unknown>) : {};
const text = (value: unknown): string | null =>
  typeof value === "string" && value !== "" ? value : null;
const count = (value: unknown): number =>
  typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : 0;
const oneOf = <T extends string>(value: unknown, allowed: readonly T[]): T | null =>
  typeof value === "string" && (allowed as readonly string[]).includes(value) ? (value as T) : null;

export type TxnRow = {
  id: string;
  statementId: string;
  accountId: string | null;
  account: string | null;
  date: string | null;
  merchant: string | null;
  description: string | null;
  amount: string;
  direction: "debit" | "credit";
  currency: string | null;
  amountAed: string | null;
  txnType: TxnType | null;
  txnTypeSource: string | null;
  spendStatus: SpendStatus | null;
  excludedReason: string | null;
  categoryId: string | null;
  category: string | null;
  match: Match | null;
};

export type TxnPage = {
  items: TxnRow[];
  total: number;
  /** With `behind`: the name of the category, merchant or account the row names by id. */
  behindName: string | null;
};

const TXN_TYPES = Object.keys(TXN_TYPE_LABELS) as TxnType[];

function parseRow(value: unknown): TxnRow | null {
  const r = record(value);
  const id = text(r.id);
  const amount = text(r.amount);
  if (!id || !amount) return null;
  return {
    id,
    statementId: text(r.statement_id) ?? "",
    accountId: text(r.account_id),
    account: text(r.account),
    date: text(r.date),
    merchant: text(r.merchant),
    description: text(r.description),
    amount,
    direction: r.direction === "credit" ? "credit" : "debit",
    currency: text(r.currency),
    amountAed: text(r.amount_aed),
    txnType: oneOf(r.txn_type, TXN_TYPES),
    txnTypeSource: text(r.txn_type_source),
    spendStatus: oneOf(r.spend_status, SPEND_STATUSES),
    excludedReason: text(r.excluded_reason),
    categoryId: text(r.category_id),
    category: text(r.category),
    match: oneOf(r.match, MATCHES),
  };
}

export function parseTxnPage(body: unknown): TxnPage {
  const b = record(body);
  const items = Array.isArray(b.items) ? b.items : [];
  return {
    items: items.map(parseRow).filter((r): r is TxnRow => r !== null),
    total: count(b.total),
    behindName: text(b.behind_name),
  };
}

export type InvoiceLink = {
  id: string;
  status: string;
  invoiceId: string;
  merchant: string | null;
  date: string | null;
  total: string | null;
  currency: string | null;
  allocated: string;
};

export type TxnDetail = TxnRow & {
  postDate: string | null;
  categorySource: string | null;
  channel: string | null;
  merchantLocation: string | null;
  merchantCity: string | null;
  merchantCountry: string | null;
  upiVpa: string | null;
  reference: string | null;
  foreignAmount: string | null;
  foreignCurrency: string | null;
  fxFee: string | null;
  canHaveCategory: boolean;
  hasMerchant: boolean;
  links: InvoiceLink[];
  suggestions: InvoiceLink[];
  pair: {
    kind: string;
    costAed: string | null;
    other: {
      id: string;
      date: string | null;
      account: string | null;
      amount: string;
      currency: string | null;
      direction: string;
    };
  } | null;
  /** "Did this pay card ••4821?" (S-36.5): the purchase (`debit`) or the card's payment asked
   * about, and the row on the other side. */
  cardPaymentQuestion: {
    kind: string;
    debit: boolean;
    other: {
      id: string;
      date: string | null;
      account: string | null;
      amount: string;
      currency: string | null;
      direction: string;
    };
  } | null;
  payee: { id: string; name: string; kind: PayeeKind; countsAsSpend: boolean } | null;
  rule: {
    id: string;
    name: string;
    txnType: TxnType | null;
    categoryId: string | null;
    category: string | null;
  } | null;
};

function parseLinks(value: unknown): InvoiceLink[] {
  return (Array.isArray(value) ? value : []).flatMap((item: unknown): InvoiceLink[] => {
    const k = record(item);
    const invoice = record(k.invoice);
    const id = text(k.id);
    const invoiceId = text(invoice.id);
    if (!id || !invoiceId) return [];
    return [
      {
        id,
        status: text(k.status) ?? "",
        invoiceId,
        merchant: text(invoice.merchant),
        date: text(invoice.date),
        total: text(invoice.total),
        currency: text(invoice.currency),
        allocated: text(k.allocated_amount) ?? "0",
      },
    ];
  });
}

export function parseTxnDetail(body: unknown): TxnDetail | null {
  const row = parseRow(body);
  if (!row) return null;
  const b = record(body);
  const payments = record(b.payments);
  const pair = record(b.pair);
  const other = record(pair.other);
  const payee = record(b.payee);
  const rule = record(b.rule);
  const otherId = text(other.id);
  const question = record(b.card_payment_question);
  const asked = record(question.other);
  const askedId = text(asked.id);
  const payeeId = text(payee.id);
  const ruleId = text(rule.id);
  return {
    ...row,
    postDate: text(b.post_date),
    categorySource: text(b.category_source),
    channel: text(b.channel),
    merchantLocation: text(b.merchant_location),
    merchantCity: text(b.merchant_city),
    merchantCountry: text(b.merchant_country),
    upiVpa: text(b.upi_vpa),
    reference: text(b.reference),
    foreignAmount: text(b.foreign_amount),
    foreignCurrency: text(b.foreign_currency),
    fxFee: text(b.fx_fee),
    canHaveCategory: b.can_have_category === true,
    hasMerchant: b.has_merchant === true,
    links: parseLinks(payments.links),
    suggestions: parseLinks(payments.suggestions),
    pair:
      text(pair.kind) && otherId
        ? {
            kind: text(pair.kind) ?? "",
            costAed: text(pair.cost_aed),
            other: {
              id: otherId,
              date: text(other.date),
              account: text(other.account),
              amount: text(other.amount) ?? "0",
              currency: text(other.currency),
              direction: text(other.direction) ?? "debit",
            },
          }
        : null,
    cardPaymentQuestion:
      text(question.kind) && askedId
        ? {
            kind: text(question.kind) ?? "",
            debit: question.debit === true,
            other: {
              id: askedId,
              date: text(asked.date),
              account: text(asked.account),
              amount: text(asked.amount) ?? "0",
              currency: text(asked.currency),
              direction: text(asked.direction) ?? "credit",
            },
          }
        : null,
    payee:
      payeeId && text(payee.name)
        ? {
            id: payeeId,
            name: text(payee.name) ?? "",
            kind: oneOf(payee.kind, PAYEE_KINDS) ?? "friend",
            countsAsSpend: payee.counts_as_spend === true,
          }
        : null,
    rule: ruleId
      ? {
          id: ruleId,
          name: text(rule.name) ?? "",
          txnType: oneOf(rule.txn_type, TXN_TYPES),
          categoryId: text(rule.category_id),
          category: text(rule.category),
        }
      : null,
  };
}

// --- words ----------------------------------------------------------------------------------

/** AED first, the original next to it; money in shows with a plus: "+AED 9,000.00". */
export function formatAmount(row: {
  amount: string;
  currency: string | null;
  amountAed: string | null;
  direction: string;
}): string {
  const sign = row.direction === "credit" ? "+" : "";
  if (row.currency === "AED" || row.currency === null) {
    return `${sign}${formatMoney(row.amount, row.currency ?? "AED")}`;
  }
  if (row.amountAed === null) return `${sign}${formatOriginal(row.amount, row.currency)}`;
  return `${sign}${formatMoney(row.amountAed, "AED")} · ${formatOriginal(row.amount, row.currency)}`;
}

/** "Purchase", or "Not typed yet". */
export function typeLabel(type: TxnType | null): string {
  return type ? TXN_TYPE_LABELS[type] : "Not typed yet";
}

/** How the row counts, in a few words: "Spending", "Not counted: card bill payment". */
export function statusLabel(row: {
  spendStatus: SpendStatus | null;
  excludedReason: string | null;
}): string {
  if (!row.spendStatus) return "Not worked out yet";
  if (row.spendStatus !== "excluded") return SPEND_STATUS_LABELS[row.spendStatus];
  const why = EXCLUDED_LABELS[row.excludedReason ?? ""];
  return why ? `Not counted: ${why.toLowerCase()}` : "Not counted";
}

/** "Merchant" names the row in lists: its merchant, else its description. */
export function rowName(row: { merchant: string | null; description: string | null }): string {
  return row.merchant ?? row.description ?? "No description";
}
