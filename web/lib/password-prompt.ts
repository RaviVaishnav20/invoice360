// The "password needed" prompt (S-24.3): a protected PDF that no saved password opens asks for
// its password, optionally saving it for an account or bank. The password is only ever sent once,
// to `POST /documents/{id}/password`, and is never kept here after that. The user can instead pick
// one of their saved passwords (S-34.5): only its id is sent, and the API tries it.

import type { Account } from "./accounts";
import {
  MAX_HINT,
  MAX_PASSWORD,
  accountBanks,
  passwordName,
  targetBody,
  targetOf,
  type SavedPassword,
} from "./passwords";

export type PasswordPrompt = {
  /** The bank the file seems to be from, or null. */
  bank: string | null;
  /** Its account, when the user has exactly one at that bank. */
  accountId: string | null;
  /** The hint saved for that bank. */
  hint: string | null;
  /** That bank is set to "ask every time": don't offer to save by default. */
  askEveryTime: boolean;
  attemptsLeft: number;
};

export const WRONG_PASSWORD = "That password didn't work. Try again.";
export const SAVED_DIDNT_OPEN = "That saved password didn't open this file.";
export const OTHER_BANK = "other";

export const passwordUrl = (id: string) => `/documents/${encodeURIComponent(id)}/password`;

const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);

/** The `password` block of a document's detail, or null when it isn't waiting for one. */
export function parsePasswordPrompt(raw: unknown): PasswordPrompt | null {
  if (typeof raw !== "object" || raw === null) return null;
  const r = raw as Record<string, unknown>;
  const left = typeof r.attempts_left === "number" ? r.attempts_left : 0;
  return {
    bank: text(r.bank),
    accountId: text(r.account_id),
    hint: text(r.hint),
    askEveryTime: r.ask_every_time === true,
    attemptsLeft: Math.max(0, Math.floor(left)),
  };
}

const sameBank = (a: string, b: string | null) => b !== null && a.toLowerCase() === b.toLowerCase();

/**
 * The banks offered under "All accounts at a bank" in "Save for": those of the user's active
 * accounts and of their saved passwords (S-34.5), each once, sorted.
 */
export function saveForBanks(
  accounts: readonly Account[],
  passwords: readonly SavedPassword[],
): string[] {
  const seen = new Map<string, string>();
  for (const bank of [...accountBanks(accounts), ...passwords.map((p) => p.bank)]) {
    const name = bank.trim();
    if (name && !seen.has(name.toLowerCase())) seen.set(name.toLowerCase(), name);
  }
  return [...seen.values()].sort((a, b) => a.localeCompare(b));
}

export type SavedChoice = { id: string; label: string };

/**
 * The saved passwords the prompt offers (S-34.5): none set to "ask every time", those for the
 * bank the file seems to be from first, then the most recently used. Labels name the account or
 * bank and the hint, never the password.
 */
export function savedChoices(
  prompt: PasswordPrompt,
  passwords: readonly SavedPassword[],
  accounts: readonly Account[],
): SavedChoice[] {
  const usable = passwords.filter((p) => !p.askEveryTime && p.id);
  const rank = (p: SavedPassword) => (sameBank(p.bank, prompt.bank) ? 0 : 1);
  return [...usable]
    .sort((a, b) => rank(a) - rank(b) || (b.lastUsedAt ?? "").localeCompare(a.lastUsedAt ?? ""))
    .map((p) => ({
      id: p.id,
      label: [passwordName(p, accounts), p.hint ? `Hint: ${p.hint}` : null]
        .filter(Boolean)
        .join(" · "),
    }));
}

/** The body of `POST /documents/{id}/password` for a saved password: its id only. */
export const savedBody = (passwordId: string) => ({ password_id: passwordId });

/**
 * What the "Save for" select starts on: the account the file seems to be from, else its bank
 * (one of the account banks, or typed in as another bank), else the first account.
 */
function startingChoice(
  prompt: PasswordPrompt,
  accounts: readonly Account[],
  passwords: readonly SavedPassword[],
): { choice: string; otherBank: string } {
  const active = accounts.filter((a) => a.status === "active");
  if (prompt.accountId && active.some((a) => a.id === prompt.accountId))
    return { choice: `account:${prompt.accountId}`, otherBank: "" };
  if (prompt.bank) {
    const known = saveForBanks(accounts, passwords).find((b) => sameBank(b, prompt.bank));
    return known
      ? { choice: `bank:${known}`, otherBank: "" }
      : { choice: OTHER_BANK, otherBank: prompt.bank };
  }
  return active[0]
    ? { choice: `account:${active[0].id}`, otherBank: "" }
    : { choice: OTHER_BANK, otherBank: "" };
}

/**
 * How the form starts: the "Save for" choice (`startingChoice`), and whether "Save" is ticked.
 * It is when the file's bank is known (from its name) and isn't set to "ask every time", so the
 * user only has to type the password. When it isn't, the user picks it after ticking "Save".
 */
export function initialChoice(
  prompt: PasswordPrompt,
  accounts: readonly Account[],
  passwords: readonly SavedPassword[] = [],
): { choice: string; otherBank: string; save: boolean } {
  return {
    ...startingChoice(prompt, accounts, passwords),
    save: prompt.bank !== null && !prompt.askEveryTime,
  };
}

/** "5 tries left", "1 try left". */
export function triesLeft(n: number): string {
  return n === 1 ? "1 try left" : `${n} tries left`;
}

export type PromptInput = {
  password: string;
  save: boolean;
  choice: string;
  otherBank: string;
  hint: string;
};

/** The problem with the form, or null. Messages never repeat the password. */
export function promptProblem(input: PromptInput): string | null {
  if (!input.password) return "Enter the password.";
  if (input.password.length > MAX_PASSWORD) return `Use at most ${MAX_PASSWORD} characters.`;
  if (!input.save) return null;
  if (!targetOf(input.choice, input.otherBank)) return "Enter the bank.";
  const hint = input.hint.trim();
  if (hint.length > MAX_HINT) return `Use at most ${MAX_HINT} characters for the hint.`;
  if (hint && hint.toLowerCase().includes(input.password.toLowerCase()))
    return "The hint can't contain the password.";
  return null;
}

/** The body of `POST /documents/{id}/password`; call only when `promptProblem` is null. */
export function promptBody(input: PromptInput) {
  const target = input.save ? targetOf(input.choice, input.otherBank) : null;
  if (!target) return { password: input.password, save: false };
  return {
    password: input.password,
    save: true,
    ...targetBody(target),
    hint: input.hint.trim() || null,
  };
}

/** Tries left after the API answered `status` with `message`. */
export function attemptsAfter(left: number, status: number, message: string): number {
  if (status === 429) return 0;
  if (status === 400 && message === WRONG_PASSWORD) return Math.max(0, left - 1);
  return left;
}
