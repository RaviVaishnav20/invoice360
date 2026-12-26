// Merging one account into another (S-34.18): which accounts it can go into, and what moves.

import { ACCOUNTS_PATH, type Account } from "@/lib/accounts";

export type MergePreview = {
  statements: number;
  transactions: number;
  invoices: number;
  documents: number;
  passwordMoves: boolean;
  passwordDropped: boolean;
  transfers: number;
};

export function mergePreviewPath(mergedId: string, keptId: string): string {
  return `${ACCOUNTS_PATH}/${mergedId}/merge-preview?into=${encodeURIComponent(keptId)}`;
}

export function mergePath(mergedId: string): string {
  return `${ACCOUNTS_PATH}/${mergedId}/merge`;
}

/** Credit cards read their own kind of statement; every other account reads a bank's. */
function statementKind(account: Account): "card" | "bank" {
  return account.type === "credit_card" ? "card" : "bank";
}

/** The accounts `merged` can go into: the other active ones in its currency and of its kind. */
export function mergeTargets(accounts: Account[], merged: Account): Account[] {
  return accounts.filter(
    (a) =>
      a.id !== merged.id &&
      a.status === "active" &&
      a.currency === merged.currency &&
      statementKind(a) === statementKind(merged),
  );
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

export function parseMergePreview(raw: unknown): MergePreview {
  const r = (raw ?? {}) as Record<string, unknown>;
  return {
    statements: count(r.statements),
    transactions: count(r.transactions),
    invoices: count(r.invoices),
    documents: count(r.documents),
    passwordMoves: r.password_moves === true,
    passwordDropped: r.password_dropped === true,
    transfers: count(r.transfers),
  };
}

function plural(n: number, one: string, many: string): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
}

/** What will move, one short line each; an empty list when nothing points at the account. */
export function mergeLines(preview: MergePreview): string[] {
  const lines: string[] = [];
  if (preview.statements > 0) lines.push(plural(preview.statements, "statement", "statements"));
  if (preview.transactions > 0) {
    lines.push(plural(preview.transactions, "transaction", "transactions"));
  }
  if (preview.invoices > 0) {
    lines.push(plural(preview.invoices, "invoice paid from it", "invoices paid from it"));
  }
  if (preview.passwordMoves) lines.push("Its saved password");
  return lines;
}

/** Notes on what changes besides moving: transfers between the two, a password left behind. */
export function mergeNotes(preview: MergePreview): string[] {
  const notes: string[] = [];
  if (preview.transfers > 0) {
    notes.push(
      `${plural(preview.transfers, "transfer", "transfers")} between the two will disappear.`,
    );
  }
  if (preview.passwordDropped) {
    notes.push("Both have a saved password: the one of the account you keep stays.");
  }
  return notes;
}
