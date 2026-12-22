import { describe, expect, it } from "vitest";

import {
  checkDetail,
  checkLabel,
  checkSummary,
  headerFieldsFor,
  headerForm,
  headerFormError,
  isDirty,
  parseStatement,
  rowForm,
  rowFormError,
  statementHref,
  toHeaderBody,
  toRowBody,
  type Statement,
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
    expect(s.pages).toEqual([{ pageNo: 1, check: "none" }]);
    expect(s.rows.map((r) => [r.rowNo, r.amountPageNo, r.check, r.duplicate])).toEqual([
      [1, 1, "ok", true],
      [2, 2, "failed", false],
    ]);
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

describe("statementHref", () => {
  it("links a finished statement only", () => {
    expect(statementHref("s 1", "needs_review")).toBe("/statements/s%201");
    expect(statementHref("s1", "processed")).toBe("/statements/s1");
    expect(statementHref("s1", "extracting")).toBeNull();
    expect(statementHref(null, "processed")).toBeNull();
  });
});
