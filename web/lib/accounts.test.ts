import { describe, expect, it } from "vitest";

import {
  bankCountry,
  accountBody,
  accountDetail,
  accountName,
  accountProblem,
  defaultCurrency,
  last4Problem,
  parseAccount,
  parseAccounts,
} from "./accounts";

const raw = {
  id: "a1",
  bank: "Emirates NBD",
  country: "AE",
  type: "credit_card",
  last4: "4821",
  currency: "AED",
  nickname: "ENBD Visa",
  card_member: "Asha K",
  type_key: null,
  status: "active",
};

describe("parseAccount", () => {
  it("reads the API's fields", () => {
    expect(parseAccount(raw)).toEqual({
      id: "a1",
      bank: "Emirates NBD",
      country: "AE",
      type: "credit_card",
      last4: "4821",
      currency: "AED",
      nickname: "ENBD Visa",
      cardMember: "Asha K",
      status: "active",
    });
  });

  it("copes with junk", () => {
    expect(parseAccounts({ detail: "x" })).toEqual([]);
    expect(parseAccount({ type: "loan", status: "gone" })).toMatchObject({
      type: "savings",
      status: "active",
      last4: null,
    });
  });
});

describe("labels", () => {
  it("uses the nickname, or the bank and type", () => {
    const visa = parseAccount(raw);
    expect(accountName(visa)).toBe("ENBD Visa");
    expect(accountName({ ...visa, nickname: null })).toBe("Emirates NBD credit card");
    expect(accountDetail(visa)).toBe("••4821 · AED");
    expect(accountDetail({ ...visa, last4: null })).toBe("AED");
  });

  it("picks the country's currency", () => {
    expect(defaultCurrency("IN")).toBe("INR");
    expect(defaultCurrency("AE")).toBe("AED");
  });

  it("builds the PUT body", () => {
    expect(accountBody(parseAccount(raw), "archived")).toMatchObject({
      card_member: "Asha K",
      status: "archived",
    });
  });
});

describe("last4Problem", () => {
  it.each(["4821", " 4821 ", "••4821", "**** 4821", "x4821"])("accepts %s", (value) => {
    expect(last4Problem(value, "credit_card")).toBeNull();
  });

  it("refuses a full number", () => {
    expect(last4Problem("4111 1111 1111 4821", "credit_card")).toMatch(/only the last 4/);
    expect(last4Problem("12345", "savings")).toMatch(/only the last 4/);
  });

  it.each(["482", "48a1", "48 21"])("refuses %s", (value) => {
    expect(last4Problem(value, "savings")).toBe("Enter the last 4 digits.");
  });

  it("lets only a wallet leave it empty", () => {
    expect(last4Problem("", "wallet")).toBeNull();
    expect(last4Problem("", "debit_card")).toBe("Enter the last 4 digits.");
  });
});

describe("accountProblem", () => {
  const input = {
    bank: "HDFC Bank",
    country: "IN",
    type: "savings" as const,
    last4: "7788",
    currency: "INR",
    nickname: null,
    card_member: null,
  };

  it("needs a bank", () => {
    expect(accountProblem({ ...input, bank: "  " })).toBe("Enter the bank.");
    expect(accountProblem(input)).toBeNull();
  });
});

describe("bankCountry", () => {
  it("finds the country of a bank a description names", () => {
    expect(bankCountry("HDFC Bank")).toBe("IN");
    expect(bankCountry("ICICI")).toBe("IN");
    expect(bankCountry("Emirates NBD")).toBe("AE");
    expect(bankCountry("Some Other Bank")).toBeNull();
    expect(bankCountry(null)).toBeNull();
  });
});
