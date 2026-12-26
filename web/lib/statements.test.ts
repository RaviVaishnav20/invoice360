import { describe, expect, it } from "vitest";

import type { Account } from "@/lib/accounts";
import {
  checkDetail,
  checkLabel,
  checkSummary,
  headerFieldsFor,
  headerForm,
  headerFormError,
  canAddAccount,
  isDirty,
  merchantPlace,
  parseStatement,
  readFromLine,
  pickableAccounts,
  promptAccount,
  promptQuestion,
  rowForm,
  rowFormError,
  rowDay,
  rowTags,
  statementHref,
  toHeaderBody,
  toRowBody,
  typeTag,
  type Statement,
  type TransferPrompt,
} from "@/lib/statements";

const body = {
  id: "s1",
  document_id: "d1",
  document_status: "needs_review",
  editable: true,
  account_label: "Emirates NBD current account ••3301",
  account_type: "bank_account",
  currency: "AED",
  period_start: "2026-11-01",
  period_end: "2026-11-30",
  opening_balance: "12500.00",
  closing_balance: "41508.42",
  previous_balance: null,
  total_due: null,
  purchases: null,
  payments: null,
  fees_and_interest: null,
  total_debits: null,
  total_credits: null,
  check_status: "failed",
  checks: [
    { name: "closing_balance", printed: "41508.42", expected: "41418.42", ok: false },
    { name: "bogus" },
  ],
  pages: [{ page_no: 1, check: "none", totals: {} }, { check: "ok" }],
  transactions: [
    {
      id: "t1",
      row_no: 1,
      page_no: 1,
      amount_page_no: 1,
      date: "2026-11-01",
      description: "CARREFOUR",
      debit: "17.00",
      credit: null,
      balance: "12483.00",
      expected_balance: "12483.00",
      amount_aed: "17.00",
      check: "ok",
      duplicate: true,
      merchant: "Carrefour",
      merchant_location: "Mall of the Emirates",
      merchant_city: "Dubai",
      merchant_country: "AE",
      txn_type: "purchase",
      category: "Groceries",
      spend_status: "spend",
      excluded_reason: null,
      transfer_kind: "cross_currency",
      transfer_cost_aed: "0.00",
      payment: "nonsense",
    },
    {
      id: "t2",
      row_no: 2,
      page_no: 1,
      amount_page_no: 2,
      date: null,
      description: null,
      debit: null,
      credit: "50.00",
      balance: "12543.00",
      expected_balance: "12533.00",
      amount_aed: null,
      check: "failed",
      instalment: "linked",
      instalment_no: 3,
      instalments_total: 12,
      reversal: "bogus",
      foreign_amount: "100.00",
      foreign_currency: "USD",
      bank_fx_rate: "3.672500000000",
      fx_fee: "7.35",
      counted: false,
      txn_type: "bogus",
      spend_status: "bogus",
      transfer_kind: "bogus",
    },
    { row_no: 3 },
  ],
};

const statement = (): Statement => parseStatement(body)!;

describe("parseStatement", () => {
  it("reads the statement, its checks and its rows", () => {
    const s = statement();
    expect(s.accountType).toBe("bank_account");
    expect(s.totals.opening_balance).toBe("12500.00");
    expect(s.totals.total_due).toBeNull();
    expect(s.checks).toEqual([
      { name: "closing_balance", printed: "41508.42", expected: "41418.42", ok: false },
      { name: "bogus", printed: null, expected: null, ok: false },
    ]);
    expect(s.pages).toEqual([{ pageNo: 1, check: "none", readFrom: "image" }]);
    expect(s.rows.map((r) => [r.rowNo, r.amountPageNo, r.check, r.duplicate])).toEqual([
      [1, 1, "ok", true],
      [2, 2, "failed", false],
    ]);
  });

  it("reads a row's instalment, reversal and foreign currency", () => {
    const [first, second] = statement().rows;
    expect([first.instalment, first.reversal, first.foreignAmount, first.counted]).toEqual([
      null,
      null,
      null,
      true,
    ]);
    expect(second).toMatchObject({
      instalment: "linked",
      instalmentNo: 3,
      instalmentsTotal: 12,
      reversal: null,
      foreignAmount: "100.00",
      foreignCurrency: "USD",
      bankFxRate: "3.672500000000",
      fxFee: "7.35",
      counted: false,
    });
  });

  it("reads a row's merchant", () => {
    const [first, second] = statement().rows;
    expect(first).toMatchObject({
      merchant: "Carrefour",
      merchantLocation: "Mall of the Emirates",
      merchantCity: "Dubai",
      merchantCountry: "AE",
    });
    expect([second.merchant, second.merchantCity]).toEqual([null, null]);
  });

  it("reads a row's type, category and spend status", () => {
    const [first, second] = statement().rows;
    expect(first).toMatchObject({
      txnType: "purchase",
      category: "Groceries",
      spendStatus: "spend",
      excludedReason: null,
    });
    expect([second.txnType, second.category, second.spendStatus]).toEqual([null, null, null]);
  });

  it("reads a row's transfer pair and its cost", () => {
    const [first, second] = statement().rows;
    expect([first.transferKind, first.transferCostAed]).toEqual(["cross_currency", "0.00"]);
    expect([second.transferKind, second.transferCostAed]).toEqual([null, null]);
  });

  it("refuses a body that isn't a statement", () => {
    expect(parseStatement(null)).toBeNull();
    expect(parseStatement({ id: "s1" })).toBeNull();
  });
});

describe("checks in words", () => {
  it("names each check", () => {
    expect(checkLabel("closing_balance")).toBe("Opening + credits − debits = closing balance");
    expect(checkLabel("page_3")).toBe("Page 3 totals match its rows");
  });

  it("shows what was printed and what the rows give, for a failed check only", () => {
    const [failed] = statement().checks;
    expect(checkDetail(failed, "AED")).toBe("Printed AED 41,508.42, rows give AED 41,418.42");
    expect(checkDetail({ ...failed, ok: true }, "AED")).toBeNull();
    expect(
      checkDetail({ name: "page_2", printed: null, expected: null, ok: false }, "AED"),
    ).toBeNull();
  });

  it("sums up what failed", () => {
    const s = statement();
    expect(checkSummary(s)).toBe("1 row and the totals don't add up.");
    expect(checkSummary({ ...s, checks: [] })).toBe("1 row doesn't add up.");
    const clean = { ...s, checks: [], rows: [s.rows[0]], checkStatus: "ok" as const };
    expect(checkSummary(clean)).toBe("Every balance adds up.");
    expect(checkSummary({ ...clean, checkStatus: "none" })).toBe(
      "This statement prints no balances to check.",
    );
  });
});

describe("forms", () => {
  it("shows the totals a bank or card prints", () => {
    expect(headerFieldsFor("bank_account")).toEqual([
      "opening_balance",
      "total_debits",
      "total_credits",
      "closing_balance",
    ]);
    expect(headerFieldsFor("credit_card")).toContain("total_due");
  });

  it("checks a row has one amount, above 0", () => {
    const form = rowForm(statement().rows[1]);
    expect(rowFormError(form)).toBeNull();
    expect(rowFormError({ ...form, debit: "5.00" })).toBe("Give a debit or a credit.");
    expect(rowFormError({ ...form, credit: "" })).toBe("Give a debit or a credit.");
    expect(rowFormError({ ...form, credit: "0" })).toBe("The amount must be more than 0.");
    expect(rowFormError({ ...form, credit: "1,250.5" })).toBeNull();
    expect(rowFormError({ ...form, balance: "abc" })).toBe("The balance isn't a number.");
  });

  it("sends a row with blanks as null and without thousands separators", () => {
    const form = { ...rowForm(statement().rows[1]), credit: " 1,250.50 ", description: "  " };
    expect(toRowBody(form)).toEqual({
      date: null,
      description: null,
      debit: null,
      credit: "1250.50",
      balance: "12543.00",
    });
  });

  it("sends every total, and knows when the form changed", () => {
    const saved = headerForm(statement());
    expect(isDirty({ ...saved }, saved)).toBe(false);
    expect(isDirty({ ...saved, closing_balance: "41,508.42" }, saved)).toBe(false);
    const changed = { ...saved, closing_balance: "41418.42" };
    expect(isDirty(changed, saved)).toBe(true);
    expect(headerFormError(changed)).toBeNull();
    expect(headerFormError({ ...saved, opening_balance: "1.2.3" })).toBe(
      "Opening balance isn't a number.",
    );
    const sent = toHeaderBody(changed);
    expect(sent.closing_balance).toBe("41418.42");
    expect(sent.total_due).toBeNull();
    expect(Object.keys(sent)).toHaveLength(9);
  });
});

describe("rowDay", () => {
  const at = (date: string | null) => ({ ...statement().rows[0], date });
  it("leaves the year out when every row is in one year", () => {
    expect(rowDay("2026-11-14", [at("2026-11-14"), at("2026-11-30"), at(null)])).toBe("14 Nov");
    expect(rowDay("2026-12-30", [at("2026-12-30"), at("2027-01-02")])).toBe("30 Dec 2026");
    expect(rowDay(null, [at("2026-11-14")])).toBe("");
  });
});

describe("statementHref", () => {
  it("links a finished statement only", () => {
    expect(statementHref("s 1", "needs_review")).toBe("/statements/s%201");
    expect(statementHref("s1", "processed")).toBe("/statements/s1");
    expect(statementHref("s1", "extracting")).toBeNull();
    expect(statementHref(null, "processed")).toBeNull();
  });
});

describe("rowTags", () => {
  const [plain, card] = statement().rows;
  const labels = (row: Partial<typeof plain>) => rowTags({ ...plain, ...row }).map((t) => t.label);

  it("says why a row isn't counted, and how it was charged", () => {
    expect(labels({ duplicate: false, txnType: null })).toEqual([]);
    expect(labels({ txnType: null })).toEqual(["Duplicate"]);
    expect(rowTags(card).map((t) => t.label)).toEqual([
      "Instalment 3/12",
      "USD 100.00 @ 3.6725, fee 7.35",
    ]);
  });

  it("names a plan booking, an instalment without its purchase, and a reversal pair", () => {
    const base = { duplicate: false, txnType: null, instalmentNo: 5, instalmentsTotal: 12 };
    expect(labels({ ...base, instalment: "not_found" })).toEqual([
      "Instalment 5/12, purchase not found",
    ]);
    expect(labels({ ...base, instalment: "booking" })).toEqual(["Plan booking"]);
    expect(labels({ ...base, reversal: "reverses" })).toEqual(["Reversal"]);
    expect(labels({ ...base, reversal: "reversed" })).toEqual(["Reversed"]);
    expect(labels({ ...base, foreignAmount: "12.00", foreignCurrency: "EUR" })).toEqual([
      "EUR 12.00",
    ]);
  });

  it("says when a payment has an invoice linked or suggested", () => {
    const base = { duplicate: false, txnType: null };
    expect(plain.payment).toBeNull(); // an unknown value reads as none
    expect(labels({ ...base, payment: "linked" })).toEqual(["Invoice linked"]);
    expect(labels({ ...base, payment: "suggested" })).toEqual(["Invoice suggested"]);
    expect(
      parseStatement({ ...body, transactions: [{ ...body.transactions[0], payment: "linked" }] })
        ?.rows[0].payment,
    ).toBe("linked");
  });

  it("shows what a transfer across currencies cost, and nothing when it cost nothing", () => {
    const base = { duplicate: false, txnType: null };
    const cost = rowTags({
      ...plain,
      ...base,
      transferKind: "exchange_house",
      transferCostAed: "1250.5",
    });
    expect(cost).toEqual([
      {
        key: "transfer-cost",
        label: "Transfer cost AED 1,250.50",
        title:
          "Lost to the exchange house's rate and charges: counted under Bank and transfer fees",
      },
    ]);
    expect(labels({ ...base, transferKind: "cross_currency", transferCostAed: "0.00" })).toEqual(
      [],
    );
    expect(labels({ ...base, transferKind: "own_transfer", transferCostAed: null })).toEqual([]);
  });
});

describe("typeTag", () => {
  const [plain] = statement().rows;
  const tag = (row: Partial<typeof plain>) => typeTag({ ...plain, duplicate: false, ...row });

  it("names the type, with the merchant's category for purchases and refunds", () => {
    expect(tag({})).toEqual({
      key: "type",
      label: "Purchase · Groceries",
      title: "Counted as spending under Groceries",
    });
    expect(tag({ txnType: "refund", spendStatus: "refund" })).toMatchObject({
      label: "Refund · Groceries",
      title: "Money back: takes spending down",
    });
    expect(tag({ txnType: "fee", category: "Bank and transfer fees" })?.label).toBe("Bank fee");
    expect(tag({ txnType: "cash_withdrawal", category: "Cash" })?.label).toBe("Cash withdrawal");
  });

  it("says how income and excluded rows count", () => {
    expect(tag({ txnType: "salary", category: null, spendStatus: "income" })).toMatchObject({
      label: "Salary",
      title: "Income, not counted as spending",
    });
    const payment = {
      txnType: "card_payment" as const,
      category: null,
      spendStatus: "excluded" as const,
      excludedReason: "card_payment",
    };
    expect(tag(payment)?.title).toBe(
      "Pays off a card whose purchases are counted, so it isn't counted",
    );
    const probable = {
      txnType: "own_transfer" as const,
      category: null,
      spendStatus: "excluded" as const,
      excludedReason: "probable_own_transfer",
    };
    expect(tag(probable)).toMatchObject({
      label: "Own transfer (to check)",
      title: "Looks like a transfer to your own account: not counted until you say whose it is",
    });
    const offPayee = {
      txnType: "sent_to_others" as const,
      category: "Transfers to others",
      spendStatus: "excluded" as const,
      excludedReason: "payee",
    };
    expect(tag(offPayee)).toMatchObject({
      label: "Sent to others",
      title: "Sent to a payee you don't count as spending",
    });
  });

  it("shows nothing before the type is known, or for an instalment", () => {
    expect(tag({ txnType: null })).toBeNull();
    expect(tag({ txnType: "instalment", instalment: "linked" })).toBeNull();
    expect(rowTags({ ...plain, duplicate: false })[0].label).toBe("Purchase · Groceries");
  });
});

describe("merchantPlace", () => {
  const [first] = statement().rows;
  const place = (row: Partial<typeof first>) => merchantPlace({ ...first, ...row });

  it("names the mall or branch and the city", () => {
    expect(place({})).toBe("Mall of the Emirates, Dubai");
    expect(place({ merchantLocation: null })).toBe("Dubai");
  });

  it("shows the country only when no city was read", () => {
    expect(place({ merchantLocation: null, merchantCity: null, merchantCountry: "GB" })).toBe("GB");
    expect(place({ merchantLocation: null, merchantCity: null, merchantCountry: null })).toBeNull();
  });
});

describe("transfer prompts", () => {
  const prompt = (p: Partial<TransferPrompt> = {}): TransferPrompt => ({
    id: "p1",
    transactionId: "t1",
    bank: "HDFC Bank",
    last4: "7788",
    state: "ask",
    accountId: null,
    accountLabel: null,
    ...p,
  });

  it("reads the statement's prompts, skipping broken ones", () => {
    const parsed = parseStatement({
      ...body,
      transfer_prompts: [
        { id: "p1", transaction_id: "t1", bank: "HDFC Bank", last4: "7788", state: "ask" },
        {
          id: "p2",
          transaction_id: "t2",
          bank: null,
          last4: "1234",
          state: "waiting",
          account_id: "a1",
          account_label: "ADCB savings account ••1234",
        },
        { id: "p3" },
      ],
    })!;
    expect(parsed.transferPrompts).toEqual([
      prompt(),
      prompt({
        id: "p2",
        transactionId: "t2",
        bank: null,
        last4: "1234",
        state: "waiting",
        accountId: "a1",
        accountLabel: "ADCB savings account ••1234",
      }),
    ]);
    expect(statement().transferPrompts).toEqual([]);
  });

  it("names the other account as far as the description does", () => {
    expect(promptAccount(prompt())).toBe("HDFC Bank ••7788");
    expect(promptAccount(prompt({ bank: null }))).toBe("an account ••7788");
    expect(promptAccount(prompt({ last4: null }))).toBe("HDFC Bank");
    expect(promptAccount(prompt({ bank: null, last4: null }))).toBeNull();
  });

  it("asks to add the account, or says what it waits for", () => {
    expect(promptQuestion(prompt())).toBe(
      "Looks like a transfer to your own account (HDFC Bank ••7788). Add it?",
    );
    expect(promptQuestion(prompt({ bank: null, last4: null }))).toBe(
      "Looks like a transfer to your own account. Which one?",
    );
    expect(promptQuestion(prompt({ last4: null }))).toBe(
      "Looks like a transfer to your own account (HDFC Bank). Which one?",
    );
    expect(
      promptQuestion(prompt({ state: "waiting", accountLabel: "ADCB savings account ••7788" })),
    ).toBe(
      "Looks like a transfer to your ADCB savings account ••7788. Upload its statement to match it.",
    );
  });

  it("adds the account only when the bank and the digits are known", () => {
    expect(canAddAccount(prompt())).toBe(true);
    expect(canAddAccount(prompt({ bank: null }))).toBe(false);
    expect(canAddAccount(prompt({ last4: null }))).toBe(false);
    expect(canAddAccount(prompt({ state: "waiting" }))).toBe(false);
  });

  it("offers the user's other active accounts, the named bank's first", () => {
    const account = (id: string, bank: string, last4: string, p: Partial<Account> = {}) => ({
      id,
      bank,
      country: "IN",
      type: "savings" as const,
      last4,
      currency: "INR",
      nickname: null,
      cardMember: null,
      status: "active" as const,
      ...p,
    });
    const accounts = [
      account("own", "ADCB", "3301"),
      account("icici", "ICICI Bank", "5521"),
      account("nre", "HDFC Bank", "4410", { nickname: "HDFC NRE" }),
      account("old", "HDFC Bank", "9999", { status: "archived" }),
      account("adcb", "ADCB", "7788"),
      account("nro", "HDFC Bank", "4420", { nickname: "HDFC NRO" }),
    ];
    const ids = (p: TransferPrompt) => pickableAccounts(accounts, p, "own").map((a) => a.id);
    expect(ids(prompt({ bank: "HDFC", last4: null }))).toEqual(["nre", "nro", "adcb", "icici"]);
    expect(ids(prompt({ bank: null, last4: null }))).toEqual(["adcb", "nre", "nro", "icici"]);
  });
});

describe("readFromLine", () => {
  const pages = (...ways: string[]) =>
    parseStatement({ ...body, pages: ways.map((w, i) => ({ page_no: i + 1, read_from: w })) })!
      .pages;

  it("says nothing when every page was read from its image", () => {
    expect(readFromLine(pages("image", "image"))).toBeNull();
    expect(readFromLine(pages())).toBeNull();
    expect(pages("bogus")[0].readFrom).toBe("image");
  });

  it("counts the pages read from text", () => {
    expect(readFromLine(pages("text", "text", "text"))).toBe("Read from text: all 3 pages.");
    expect(readFromLine(pages("text"))).toBe("Read from its text.");
  });

  it("names the pages read from their image", () => {
    expect(readFromLine(pages("text", "text_then_image", "text"))).toBe(
      "Read from text: 2 of 3 pages; page 2 from its image.",
    );
    expect(readFromLine(pages("text", "text_then_image", "image", "text"))).toBe(
      "Read from text: 2 of 4 pages; pages 2 and 3 from their image.",
    );
    expect(readFromLine(pages("text", ...Array<string>(7).fill("text_then_image")))).toBe(
      "Read from text: 1 of 8 pages; 7 pages from their image.",
    );
  });

  it("says when no page's text added up", () => {
    expect(readFromLine(pages("text_then_image", "image"))).toBe(
      "Read from the page images: the text didn't add up.",
    );
  });
});
