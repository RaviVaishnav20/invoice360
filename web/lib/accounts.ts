// Accounts and cards (S-24.1): parsing the API's answers, labels and the last-4 check.

export const ACCOUNT_TYPES = [
  { value: "credit_card", label: "Credit card" },
  { value: "debit_card", label: "Debit card" },
  { value: "savings", label: "Savings account" },
  { value: "current", label: "Current account" },
  { value: "wallet", label: "Wallet" },
] as const;

export type AccountType = (typeof ACCOUNT_TYPES)[number]["value"];
export type AccountStatus = "active" | "archived";

export type Account = {
  id: string;
  bank: string;
  country: string;
  type: AccountType;
  last4: string | null;
  currency: string;
  nickname: string | null;
  cardMember: string | null;
  status: AccountStatus;
};

/** What the add and edit forms send; `PUT` also sends `status`. */
export type AccountInput = {
  bank: string;
  country: string;
  type: AccountType;
  last4: string | null;
  currency: string;
  nickname: string | null;
  card_member: string | null;
};

export const ACCOUNTS_PATH = "/accounts";
export const MAX_TEXT = 100;

/** Banks and wallets offered as suggestions; any other name can be typed. */
export const BANK_SUGGESTIONS: Record<string, readonly string[]> = {
  AE: [
    "ADCB",
    "ADIB",
    "Citibank",
    "Commercial Bank of Dubai",
    "Dubai Islamic Bank",
    "Emirates Islamic",
    "Emirates NBD",
    "First Abu Dhabi Bank",
    "HSBC",
    "Mashreq",
    "RAKBANK",
    "Wio Bank",
    "Careem Pay",
  ],
  IN: [
    "Axis Bank",
    "Bank of Baroda",
    "Federal Bank",
    "HDFC Bank",
    "ICICI Bank",
    "IDFC FIRST Bank",
    "IndusInd Bank",
    "Kotak Mahindra Bank",
    "State Bank of India",
    "Yes Bank",
    "Amazon Pay",
    "Paytm",
    "PhonePe",
  ],
};

const CARD_TYPES: readonly AccountType[] = ["credit_card", "debit_card"];

export function isCard(type: AccountType): boolean {
  return CARD_TYPES.includes(type);
}

export function typeLabel(type: AccountType): string {
  return ACCOUNT_TYPES.find((t) => t.value === type)?.label ?? type;
}

/** The currency an account in `country` usually has. */
export function defaultCurrency(country: string): string {
  return country === "IN" ? "INR" : "AED";
}

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function optional(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function accountType(value: unknown): AccountType {
  return ACCOUNT_TYPES.find((t) => t.value === value)?.value ?? "savings";
}

export function parseAccount(raw: unknown): Account {
  const r = (raw ?? {}) as Record<string, unknown>;
  return {
    id: str(r.id),
    bank: str(r.bank),
    country: str(r.country),
    type: accountType(r.type),
    last4: optional(r.last4),
    currency: str(r.currency),
    nickname: optional(r.nickname),
    cardMember: optional(r.card_member),
    status: r.status === "archived" ? "archived" : "active",
  };
}

/** The country of a bank named in a description ("HDFC Bank" → IN), from the suggestions; null
 * when none or several fit. */
export function bankCountry(bank: string | null): string | null {
  const name = (bank ?? "").trim().toLowerCase();
  if (!name) return null;
  const fits = Object.entries(BANK_SUGGESTIONS)
    .filter(([, banks]) =>
      banks.some((b) => {
        const known = b.toLowerCase();
        return name.includes(known) || known.includes(name);
      }),
    )
    .map(([country]) => country);
  return fits.length === 1 ? fits[0] : null;
}

export function parseAccounts(raw: unknown): Account[] {
  return Array.isArray(raw) ? raw.map(parseAccount) : [];
}

/** "ENBD Visa" or, without a nickname, "Emirates NBD credit card". */
export function accountName(account: Account): string {
  return account.nickname ?? `${account.bank} ${typeLabel(account.type).toLowerCase()}`;
}

/** "ENBD Visa ••4821": how a menu of accounts names one. */
export function accountChoice(account: Account): string {
  return account.last4 ? `${accountName(account)} ••${account.last4}` : accountName(account);
}

/** The accounts a menu offers: the active ones, and `keep` (the one already chosen) even if
 * archived. */
export function accountChoices(accounts: Account[], keep: string | null): Account[] {
  return accounts.filter((a) => a.status === "active" || a.id === keep);
}

/** "••4821 · AED", or just the currency for a wallet without a number. */
export function accountDetail(account: Account): string {
  return account.last4 ? `••${account.last4} · ${account.currency}` : account.currency;
}

/** `account` as the body of a `PUT`, with `status` set. */
export function accountBody(account: Account, status: AccountStatus) {
  return {
    bank: account.bank,
    country: account.country,
    type: account.type,
    last4: account.last4,
    currency: account.currency,
    nickname: account.nickname,
    card_member: account.cardMember,
    status,
  };
}

/**
 * The problem with what was typed for the last 4 digits, or null. Mirrors `clean_last4` in
 * `api/app/accounts/service.py`: mask characters around the digits are fine, more digits are not.
 */
export function last4Problem(value: string, type: AccountType): string | null {
  const raw = value.trim();
  if (!raw) return type === "wallet" ? null : "Enter the last 4 digits.";
  const digits = raw.replace(/\D/g, "");
  if (digits.length > 4) return "Enter only the last 4 digits, not the full number.";
  if (!/^[\s•·*xX-]*\d{4}$/.test(raw)) return "Enter the last 4 digits.";
  return null;
}

/** The problem with the form, or null. */
export function accountProblem(input: AccountInput): string | null {
  if (!input.bank.trim()) return "Enter the bank.";
  if (input.bank.trim().length > MAX_TEXT) return `Use at most ${MAX_TEXT} characters.`;
  return last4Problem(input.last4 ?? "", input.type);
}
