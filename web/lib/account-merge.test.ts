import { describe, expect, it } from "vitest";

import {
  mergeLines,
  mergeNotes,
  mergePath,
  mergePreviewPath,
  mergeTargets,
  parseMergePreview,
} from "@/lib/account-merge";
import type { Account } from "@/lib/accounts";

function account(id: string, overrides: Partial<Account> = {}): Account {
  return {
    id,
    bank: "ADCB",
    country: "AE",
    type: "savings",
    last4: "1111",
    currency: "AED",
    nickname: null,
    cardMember: null,
    status: "active",
    ...overrides,
  };
}

describe("mergeTargets", () => {
  it("offers the other active accounts of the same currency and kind", () => {
    const merged = account("a");
    const accounts = [
      merged,
      account("current", { type: "current" }),
      account("debit", { type: "debit_card" }),
      account("wallet", { type: "wallet", last4: null }),
      account("usd", { currency: "USD" }),
      account("card", { type: "credit_card" }),
      account("archived", { status: "archived" }),
    ];
    expect(mergeTargets(accounts, merged).map((a) => a.id)).toEqual(["current", "debit", "wallet"]);
  });

  it("a credit card goes only into another credit card", () => {
    const card = account("card", { type: "credit_card" });
    const accounts = [card, account("savings"), account("other", { type: "credit_card" })];
    expect(mergeTargets(accounts, card).map((a) => a.id)).toEqual(["other"]);
  });
});

describe("the preview", () => {
  it("reads the API's answer, safely", () => {
    expect(
      parseMergePreview({
        statements: 2,
        transactions: 31,
        invoices: 1,
        documents: 2,
        password_moves: true,
        password_dropped: false,
        transfers: 1,
      }),
    ).toEqual({
      statements: 2,
      transactions: 31,
      invoices: 1,
      documents: 2,
      passwordMoves: true,
      passwordDropped: false,
      transfers: 1,
    });
    expect(parseMergePreview(null)).toEqual({
      statements: 0,
      transactions: 0,
      invoices: 0,
      documents: 0,
      passwordMoves: false,
      passwordDropped: false,
      transfers: 0,
    });
  });

  it("says what moves, one line each, and skips what is empty", () => {
    const preview = parseMergePreview({ statements: 1, transactions: 1240, invoices: 2 });
    expect(mergeLines(preview)).toEqual([
      "1 statement",
      "1,240 transactions",
      "2 invoices paid from it",
    ]);
    expect(mergeLines(parseMergePreview({ invoices: 1, password_moves: true }))).toEqual([
      "1 invoice paid from it",
      "Its saved password",
    ]);
    expect(mergeLines(parseMergePreview({}))).toEqual([]);
  });

  it("notes transfers between the two and a password left behind", () => {
    expect(mergeNotes(parseMergePreview({ transfers: 2, password_dropped: true }))).toEqual([
      "2 transfers between the two will disappear.",
      "Both have a saved password: the one of the account you keep stays.",
    ]);
    expect(mergeNotes(parseMergePreview({}))).toEqual([]);
  });
});

it("builds the paths", () => {
  expect(mergePreviewPath("a", "b")).toBe("/accounts/a/merge-preview?into=b");
  expect(mergePath("a")).toBe("/accounts/a/merge");
});
