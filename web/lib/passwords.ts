// Saved statement passwords (S-24.2): parsing the API's answers, labels and the form checks.
// The API is write-only: no answer ever carries a password, so nothing here holds one after saving.

import { accountName, type Account } from "./accounts";

export type SavedPassword = {
  id: string;
  accountId: string | null;
  bank: string;
  hint: string | null;
  askEveryTime: boolean;
  lastUsedAt: string | null;
};

export const PASSWORDS_PATH = "/passwords";
export const MAX_PASSWORD = 128;
export const MAX_HINT = 100;

/** The choice of what a password is for: one account (`account:<id>`) or a whole bank. */
export type Target = { accountId: string } | { bank: string };

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function optional(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

export function parsePassword(raw: unknown): SavedPassword {
  const r = (raw ?? {}) as Record<string, unknown>;
  return {
    id: str(r.id),
    accountId: optional(r.account_id),
    bank: str(r.bank),
    hint: optional(r.hint),
    askEveryTime: r.ask_every_time === true,
    lastUsedAt: optional(r.last_used_at),
  };
}

export function parsePasswords(raw: unknown): SavedPassword[] {
  return Array.isArray(raw) ? raw.map(parsePassword) : [];
}

/** "ENBD Visa" for an account's password, "Emirates NBD (all accounts)" for a bank's. */
export function passwordName(saved: SavedPassword, accounts: readonly Account[]): string {
  if (saved.accountId) {
    const account = accounts.find((a) => a.id === saved.accountId);
    return account ? accountName(account) : saved.bank;
  }
  return `${saved.bank} (all accounts)`;
}

/** The banks of the user's active accounts, each once, for the "whole bank" choices. */
export function accountBanks(accounts: readonly Account[]): string[] {
  const seen = new Map<string, string>();
  for (const a of accounts) {
    if (a.status === "active" && !seen.has(a.bank.toLowerCase()))
      seen.set(a.bank.toLowerCase(), a.bank);
  }
  return [...seen.values()].sort((a, b) => a.localeCompare(b));
}

/** The value of the "For" select: `account:<id>`, `bank:<name>`, or `other` (type a bank). */
export function targetOf(choice: string, otherBank: string): Target | null {
  if (choice.startsWith("account:")) return { accountId: choice.slice("account:".length) };
  if (choice.startsWith("bank:")) return { bank: choice.slice("bank:".length) };
  const bank = otherBank.trim();
  return bank ? { bank } : null;
}

export type PasswordInput = {
  password: string;
  hint: string;
  askEveryTime: boolean;
};

/**
 * The problem with the form, or null. Mirrors `_checked` in `api/app/passwords/service.py`.
 * Messages never repeat the password.
 */
export function passwordProblem(input: PasswordInput): string | null {
  const hint = input.hint.trim();
  if (hint.length > MAX_HINT) return `Use at most ${MAX_HINT} characters for the hint.`;
  if (input.askEveryTime) return null;
  if (!input.password) return 'Enter the password, or choose "Ask every time".';
  if (input.password.length > MAX_PASSWORD) return `Use at most ${MAX_PASSWORD} characters.`;
  if (hint && hint.toLowerCase().includes(input.password.toLowerCase()))
    return "The hint can't contain the password.";
  return null;
}

/** The body of a `POST` or `PUT`: no password at all when the user is asked every time. */
export function secretBody(input: PasswordInput) {
  return {
    password: input.askEveryTime ? null : input.password,
    hint: input.hint.trim() || null,
    ask_every_time: input.askEveryTime,
  };
}

export function targetBody(target: Target) {
  return "accountId" in target ? { account_id: target.accountId } : { bank: target.bank };
}
