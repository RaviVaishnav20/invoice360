import { describe, expect, it } from "vitest";

import type { Account } from "./accounts";
import {
  accountBanks,
  parsePassword,
  parsePasswords,
  passwordName,
  passwordProblem,
  secretBody,
  targetBody,
  targetOf,
} from "./passwords";

const visa: Account = {
  id: "a1",
  bank: "Emirates NBD",
  country: "AE",
  type: "credit_card",
  last4: "4821",
  currency: "AED",
  nickname: "ENBD Visa",
  cardMember: null,
  status: "active",
};
const savings: Account = { ...visa, id: "a2", type: "savings", nickname: null, last4: "1100" };
const hdfc: Account = { ...visa, id: "a3", bank: "HDFC Bank", country: "IN", nickname: null };
const archived: Account = { ...visa, id: "a4", bank: "Mashreq", status: "archived" };

describe("parsePassword", () => {
  it("reads the API's fields", () => {
    expect(
      parsePassword({
        id: "p1",
        account_id: "a1",
        bank: "Emirates NBD",
        hint: "DOB",
        ask_every_time: false,
        last_used_at: "2026-12-01T08:00:00Z",
        updated_at: "2026-12-01T08:00:00Z",
      }),
    ).toEqual({
      id: "p1",
      accountId: "a1",
      bank: "Emirates NBD",
      hint: "DOB",
      askEveryTime: false,
      lastUsedAt: "2026-12-01T08:00:00Z",
    });
  });

  it("copes with missing fields and bad input", () => {
    expect(parsePassword(null)).toEqual({
      id: "",
      accountId: null,
      bank: "",
      hint: null,
      askEveryTime: false,
      lastUsedAt: null,
    });
    expect(parsePasswords({ not: "a list" })).toEqual([]);
  });
});

describe("passwordName", () => {
  const base = { id: "p", hint: null, askEveryTime: false, lastUsedAt: null };

  it("names an account's password after the account", () => {
    expect(passwordName({ ...base, accountId: "a1", bank: "Emirates NBD" }, [visa])).toBe(
      "ENBD Visa",
    );
  });

  it("falls back to the bank when the account isn't loaded", () => {
    expect(passwordName({ ...base, accountId: "zz", bank: "Emirates NBD" }, [])).toBe(
      "Emirates NBD",
    );
  });

  it("says a bank's password is for all its accounts", () => {
    expect(passwordName({ ...base, accountId: null, bank: "FAB" }, [visa])).toBe(
      "FAB (all accounts)",
    );
  });
});

describe("accountBanks", () => {
  it("lists each active account's bank once, sorted", () => {
    expect(accountBanks([hdfc, visa, savings, archived])).toEqual(["Emirates NBD", "HDFC Bank"]);
  });
});

describe("targetOf", () => {
  it("reads the select's value", () => {
    expect(targetOf("account:a1", "")).toEqual({ accountId: "a1" });
    expect(targetOf("bank:HDFC Bank", "")).toEqual({ bank: "HDFC Bank" });
    expect(targetOf("other", "  ADCB ")).toEqual({ bank: "ADCB" });
    expect(targetOf("other", "  ")).toBeNull();
  });

  it("becomes the API's fields", () => {
    expect(targetBody({ accountId: "a1" })).toEqual({ account_id: "a1" });
    expect(targetBody({ bank: "ADCB" })).toEqual({ bank: "ADCB" });
  });
});

describe("passwordProblem", () => {
  it("needs a password unless asked every time", () => {
    expect(passwordProblem({ password: "", hint: "", askEveryTime: false })).toBe(
      'Enter the password, or choose "Ask every time".',
    );
    expect(passwordProblem({ password: "", hint: "", askEveryTime: true })).toBeNull();
    expect(passwordProblem({ password: "Zq7k", hint: "DOB", askEveryTime: false })).toBeNull();
  });

  it("refuses a hint that gives the password away, without repeating it", () => {
    const problem = passwordProblem({
      password: "Zq7kPw3x",
      hint: "it is zq7kpw3x",
      askEveryTime: false,
    });
    expect(problem).toBe("The hint can't contain the password.");
    expect(problem).not.toContain("Zq7k");
  });

  it("checks lengths", () => {
    expect(passwordProblem({ password: "x".repeat(129), hint: "", askEveryTime: false })).toBe(
      "Use at most 128 characters.",
    );
    expect(passwordProblem({ password: "x", hint: "h".repeat(101), askEveryTime: true })).toBe(
      "Use at most 100 characters for the hint.",
    );
  });
});

describe("secretBody", () => {
  it("sends no password when asked every time", () => {
    expect(secretBody({ password: "typed", hint: " ", askEveryTime: true })).toEqual({
      password: null,
      hint: null,
      ask_every_time: true,
    });
    expect(secretBody({ password: "Zq7k", hint: " DOB ", askEveryTime: false })).toEqual({
      password: "Zq7k",
      hint: "DOB",
      ask_every_time: false,
    });
  });
});
