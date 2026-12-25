import { describe, expect, it } from "vitest";

import type { Account } from "@/lib/accounts";
import {
  OTHER_BANK,
  WRONG_PASSWORD,
  attemptsAfter,
  initialChoice,
  parsePasswordPrompt,
  passwordUrl,
  promptBody,
  promptProblem,
  saveForBanks,
  savedBody,
  savedChoices,
  triesLeft,
  type PasswordPrompt,
} from "@/lib/password-prompt";
import type { SavedPassword } from "@/lib/passwords";

const account = (over: Partial<Account>): Account => ({
  id: "a1",
  bank: "Emirates NBD",
  country: "AE",
  type: "credit_card",
  last4: "4821",
  currency: "AED",
  nickname: null,
  cardMember: null,
  status: "active",
  ...over,
});

const prompt = (over: Partial<PasswordPrompt> = {}): PasswordPrompt => ({
  bank: null,
  accountId: null,
  hint: null,
  askEveryTime: false,
  attemptsLeft: 5,
  ...over,
});

const input = {
  password: "s3cret",
  save: true,
  choice: "account:a1",
  otherBank: "",
  hint: "",
};

describe("parsePasswordPrompt", () => {
  it("reads the block and ignores anything else", () => {
    expect(
      parsePasswordPrompt({
        bank: "FAB",
        account_id: null,
        hint: "",
        ask_every_time: true,
        attempts_left: 3,
      }),
    ).toEqual(prompt({ bank: "FAB", askEveryTime: true, attemptsLeft: 3 }));
    expect(parsePasswordPrompt(null)).toBeNull();
    expect(parsePasswordPrompt({ attempts_left: -2 })?.attemptsLeft).toBe(0);
  });
});

describe("initialChoice", () => {
  const accounts = [account({}), account({ id: "a2", bank: "FAB", last4: "1111" })];

  it("starts on the account the file seems to be from", () => {
    expect(initialChoice(prompt({ bank: "Emirates NBD", accountId: "a1" }), accounts)).toEqual({
      choice: "account:a1",
      otherBank: "",
      save: true,
    });
  });

  it("starts on the bank, or types it in when it isn't an account's", () => {
    expect(initialChoice(prompt({ bank: "fab" }), accounts).choice).toBe("bank:FAB");
    expect(initialChoice(prompt({ bank: "Airtel" }), accounts)).toEqual({
      choice: OTHER_BANK,
      otherBank: "Airtel",
      save: true,
    });
  });

  it("starts on the first account, or another bank when there is none", () => {
    expect(initialChoice(prompt(), accounts).choice).toBe("account:a1");
    expect(initialChoice(prompt(), [])).toEqual({
      choice: OTHER_BANK,
      otherBank: "",
      save: false,
    });
    const archived = [account({ status: "archived" })];
    expect(initialChoice(prompt({ accountId: "a1" }), archived).choice).toBe(OTHER_BANK);
  });
});

describe("saving by default", () => {
  it("is on only when the bank is known and not set to ask every time", () => {
    expect(initialChoice(prompt({ bank: "FAB" }), []).save).toBe(true);
    expect(initialChoice(prompt({ bank: "FAB", askEveryTime: true }), []).save).toBe(false);
    expect(initialChoice(prompt(), [account({})]).save).toBe(false);
  });
});

describe("promptProblem", () => {
  it("needs a password, and a bank and a safe hint only when saving", () => {
    expect(promptProblem({ ...input, password: "" })).toBe("Enter the password.");
    expect(promptProblem({ ...input, password: "x".repeat(129) })).toBe(
      "Use at most 128 characters.",
    );
    expect(promptProblem(input)).toBeNull();
    expect(promptProblem({ ...input, choice: OTHER_BANK })).toBe("Enter the bank.");
    expect(promptProblem({ ...input, save: false, choice: OTHER_BANK })).toBeNull();
    expect(promptProblem({ ...input, hint: "It is S3CRET" })).toBe(
      "The hint can't contain the password.",
    );
    expect(promptProblem({ ...input, save: false, hint: "s3cret" })).toBeNull();
  });
});

describe("promptBody", () => {
  it("sends the target and hint only when saving", () => {
    expect(promptBody({ ...input, hint: "  PIN " })).toEqual({
      password: "s3cret",
      save: true,
      account_id: "a1",
      hint: "PIN",
    });
    expect(promptBody({ ...input, choice: OTHER_BANK, otherBank: " Airtel " })).toEqual({
      password: "s3cret",
      save: true,
      bank: "Airtel",
      hint: null,
    });
    expect(promptBody({ ...input, save: false, hint: "PIN" })).toEqual({
      password: "s3cret",
      save: false,
    });
  });
});

describe("tries", () => {
  it("counts down on a wrong password and stops at a 429", () => {
    expect(attemptsAfter(5, 400, WRONG_PASSWORD)).toBe(4);
    expect(attemptsAfter(1, 400, WRONG_PASSWORD)).toBe(0);
    expect(attemptsAfter(3, 400, "Enter the bank.")).toBe(3);
    expect(attemptsAfter(3, 429, "Too many wrong passwords.")).toBe(0);
    expect(triesLeft(1)).toBe("1 try left");
    expect(triesLeft(4)).toBe("4 tries left");
  });

  it("posts to the document's password endpoint", () => {
    expect(passwordUrl("d 1")).toBe("/documents/d%201/password");
  });
});

const savedPw = (over: Partial<SavedPassword>): SavedPassword => ({
  id: "p1",
  accountId: null,
  bank: "FAB",
  hint: null,
  askEveryTime: false,
  lastUsedAt: null,
  ...over,
});

describe("savedChoices (S-34.5)", () => {
  const passwords = [
    savedPw({ id: "fab", bank: "FAB", hint: "PIN", lastUsedAt: "2026-12-01T00:00:00Z" }),
    savedPw({ id: "hdfc", bank: "HDFC", lastUsedAt: "2026-12-20T00:00:00Z" }),
    savedPw({ id: "enbd", bank: "Emirates NBD" }),
    savedPw({ id: "ask", bank: "ADCB", askEveryTime: true }),
  ];

  it("puts the file's bank first, then the most recently used, and leaves out ask every time", () => {
    const choices = savedChoices(prompt({ bank: "emirates nbd" }), passwords, []);
    expect(choices.map((c) => c.id)).toEqual(["enbd", "hdfc", "fab"]);
  });

  it("labels each by account or bank and hint, never anything else", () => {
    const enbd = account({ id: "a1", nickname: "ENBD Visa" });
    const choices = savedChoices(
      prompt(),
      [savedPw({ id: "x", accountId: "a1", bank: "Emirates NBD", hint: "DOB" }), passwords[0]],
      [enbd],
    );
    // FAB's was used more recently, and no bank is known for the file.
    expect(choices).toEqual([
      { id: "fab", label: "FAB (all accounts) · Hint: PIN" },
      { id: "x", label: "ENBD Visa · Hint: DOB" },
    ]);
  });

  it("is empty when nothing usable is saved", () => {
    expect(savedChoices(prompt(), [passwords[3]], [])).toEqual([]);
  });

  it("sends only the id", () => {
    expect(savedBody("p1")).toEqual({ password_id: "p1" });
  });
});

describe("saveForBanks (S-34.5)", () => {
  it("lists the banks of accounts and of saved passwords, each once", () => {
    const banks = saveForBanks(
      [account({ bank: "Emirates NBD" }), account({ id: "a2", bank: "ADCB", status: "archived" })],
      [savedPw({ bank: "emirates nbd" }), savedPw({ bank: "HDFC" })],
    );
    expect(banks).toEqual(["Emirates NBD", "HDFC"]);
  });

  it("lets the starting choice be a saved password's bank", () => {
    const start = initialChoice(prompt({ bank: "HDFC" }), [], [savedPw({ bank: "HDFC" })]);
    expect(start.choice).toBe("bank:HDFC");
  });
});
