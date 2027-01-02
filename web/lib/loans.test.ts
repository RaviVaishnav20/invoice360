import { describe, expect, it } from "vitest";

import {
  closedLine,
  editBody,
  gapLine,
  loanForm,
  loanMoney,
  loanName,
  nextPaymentFigure,
  parseLoan,
  parseLoans,
  splitLoans,
  type Loan,
} from "@/lib/loans";

const RAW = {
  id: "l1",
  lender: "Emirates NBD",
  loan_last4: "3210",
  kind: "personal",
  currency: "AED",
  start_date: "2026-01-05",
  amount: "50000.00",
  amount_aed: "50000.00",
  monthly_payment: "2300.00",
  monthly_payment_aed: "2300.00",
  rate: null,
  status: "active",
  closed_on: null,
  closed_reason: null,
  paid: "6900.00",
  paid_aed: "6900.00",
  left: "43100.00",
  left_aed: "43100.00",
  payments: 3,
  last_payment: "2026-04-05",
  next_payment: "2026-05-05",
  needs_check: false,
  edited: [],
  months: [
    { month: "2026-02", amount: "2300.00", amount_aed: "2300.00" },
    { month: "bad", amount: "1.00", amount_aed: null },
  ],
};

function loan(over: Partial<Loan> = {}): Loan {
  const parsed = parseLoan(RAW);
  if (!parsed) throw new Error("fixture");
  return { ...parsed, ...over };
}

describe("parseLoan", () => {
  it("reads the API's loan", () => {
    const l = loan();
    expect(l).toMatchObject({
      id: "l1",
      last4: "3210",
      kind: "personal",
      paid: "6900.00",
      nextPayment: "2026-05-05",
      needsCheck: false,
    });
    expect(l.months).toEqual([{ month: "2026-02", amount: "2300.00", amountAed: "2300.00" }]);
  });

  it("drops what isn't a loan and reads unknown values safely", () => {
    expect(parseLoan({ id: "x" })).toBeNull();
    expect(parseLoan(null)).toBeNull();
    const odd = parseLoan({ ...RAW, kind: "boat", status: "weird", loan_last4: "12", paid: "x" });
    expect(odd).toMatchObject({ kind: "other", status: "active", last4: null, paid: "0.00" });
    expect(parseLoans([RAW, 5, { lender: "No id" }])).toHaveLength(1);
    expect(parseLoans("nope")).toEqual([]);
  });
});

describe("showing a loan", () => {
  it("names it with the last 4 of its number", () => {
    expect(loanName(loan())).toBe("Emirates NBD ••3210");
    expect(loanName(loan({ last4: null }))).toBe("Emirates NBD");
  });

  it("shows AED first, the original next to it", () => {
    expect(loanMoney(loan(), "2300.00", "2300.00")).toBe("AED 2,300.00");
    expect(loanMoney(loan({ currency: "INR" }), "52000.00", "2288.00")).toBe(
      "AED 2,288.00 · ₹52,000",
    );
    expect(loanMoney(loan(), null, null)).toBe("Not known");
  });

  it("says why a loan closed", () => {
    expect(closedLine({ closedReason: "paid_off", closedOn: "2026-04-10" })).toBe(
      "Paid off · 10 Apr 2026",
    );
    expect(closedLine({ closedReason: "final_row", closedOn: null })).toBe("Settled");
    expect(closedLine({ closedReason: "user", closedOn: null })).toBe("Marked closed");
  });

  it("says since when no payment was seen", () => {
    expect(gapLine({ lastPayment: "2026-04-05" })).toBe("No payment since Apr 2026");
    expect(gapLine({ lastPayment: null })).toBe("No payments found");
  });

  it("splits active from closed", () => {
    const closed = loan({ id: "l2", status: "closed" });
    expect(splitLoans([loan(), closed])).toEqual({ active: [loan()], closed: [closed] });
  });
});

describe("editBody", () => {
  it("sends only what changed", () => {
    const l = loan();
    expect(editBody(l, loanForm(l))).toEqual({ ok: true, body: {} });
    const form = { ...loanForm(l), lender: "  ENBD   loan ", amount: "48,000", rate: "6.25" };
    expect(editBody(l, form)).toEqual({
      ok: true,
      body: { lender: "ENBD loan", amount: "48000", rate: "6.25" },
    });
    expect(editBody(l, { ...loanForm(l), amount: "50000" })).toEqual({ ok: true, body: {} });
    expect(editBody(l, { ...loanForm(l), monthlyPayment: "" })).toEqual({
      ok: true,
      body: { monthly_payment: null },
    });
  });

  it("refuses what the API would", () => {
    const l = loan();
    expect(editBody(l, { ...loanForm(l), lender: " " })).toEqual({
      ok: false,
      message: "Enter the lender.",
    });
    expect(editBody(l, { ...loanForm(l), amount: "-3" }).ok).toBe(false);
    expect(editBody(l, { ...loanForm(l), rate: "120" }).ok).toBe(false);
    expect(editBody(l, { ...loanForm(l), monthlyPayment: "0" }).ok).toBe(false);
  });
});

describe("nextPaymentFigure", () => {
  const today = "2026-06-10";
  it("shows a date still to come", () => {
    expect(nextPaymentFigure({ status: "active", nextPayment: "2026-06-15" }, today)).toEqual({
      value: "15 Jun 2026",
    });
    expect(nextPaymentFigure({ status: "active", nextPayment: today }, today).value).toBe(
      "10 Jun 2026",
    );
  });

  it("doesn't show a date that has passed as the next payment on an active loan", () => {
    const shown = nextPaymentFigure({ status: "active", nextPayment: "2026-05-05" }, today);
    expect(shown.value).toBe("Not seen yet");
    expect(shown.hint).toBe("Was due 5 May 2026");
  });

  it("says when it isn't known", () => {
    expect(nextPaymentFigure({ status: "active", nextPayment: null }, today)).toEqual({
      value: "Not known",
    });
  });
});
