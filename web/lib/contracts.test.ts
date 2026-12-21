import { describe, expect, it } from "vitest";

import {
  contractTitle,
  contractUntil,
  formatFee,
  formatTerm,
  formFromContract,
  isDirty,
  parseContract,
  toEditBody,
  type Contract,
} from "@/lib/contracts";

const BODY = {
  id: "c1",
  document_id: "d1",
  document_status: "processed",
  provider: "Etisalat by e&",
  service: "internet",
  plan: "eLife 500",
  fee: "389.00",
  currency: "AED",
  fee_period: "monthly",
  fee_aed: "389.00",
  start_date: "2026-12-14",
  min_term_months: 12,
  end_date: "2027-12-14",
  end_date_estimated: true,
  notice_days: 30,
  notice_by: "2027-11-14",
  auto_renews: true,
  early_termination_fee: "1500.00",
  account_last4: "4821",
  reviewed: false,
};

const contract = (): Contract => parseContract(BODY) as Contract;

describe("parseContract", () => {
  it("reads the terms", () => {
    expect(contract()).toMatchObject({
      id: "c1",
      documentId: "d1",
      provider: "Etisalat by e&",
      minTermMonths: 12,
      endDateEstimated: true,
      noticeBy: "2027-11-14",
      autoRenews: true,
      accountLast4: "4821",
    });
  });

  it("needs an id and a document", () => {
    expect(parseContract({ id: "c1" })).toBeNull();
    expect(parseContract(null)).toBeNull();
  });

  it("reads missing terms as null", () => {
    const c = parseContract({ id: "c1", document_id: "d1", auto_renews: null, notice_days: 1.5 });
    expect(c).toMatchObject({ autoRenews: null, noticeDays: null, provider: null });
    expect(contractTitle(c as Contract)).toBe("Contract");
  });
});

describe("formatting", () => {
  it("shows the fee AED first, per period", () => {
    expect(formatFee(contract())).toBe("AED 389.00 a month");
    expect(formatFee({ fee: "999", currency: "INR", feeAed: "43.50", feePeriod: "yearly" })).toBe(
      "AED 43.50 · ₹999 a year",
    );
    expect(formatFee({ fee: "10.00", currency: "AED", feeAed: "10.00", feePeriod: "other" })).toBe(
      "AED 10.00",
    );
    expect(formatFee({ fee: null, currency: null, feeAed: null, feePeriod: null })).toBe(
      "Fee not found",
    );
  });

  it("says until when", () => {
    expect(contractUntil("2027-12-14")).toBe("Contract until 14 Dec 2027");
    expect(contractUntil(null)).toBeNull();
  });

  it("names the term", () => {
    expect(formatTerm(12)).toBe("12 months");
    expect(formatTerm(1)).toBe("1 month");
    expect(formatTerm(0)).toBe("No minimum term");
    expect(formatTerm(null)).toBe("Not found");
  });
});

describe("the form", () => {
  it("round-trips the saved terms", () => {
    const form = formFromContract(contract());
    expect(form.auto_renews).toBe("yes");
    expect(form.min_term_months).toBe("12");
    expect(isDirty(form, formFromContract(contract()))).toBe(false);
    expect(toEditBody(form)).toEqual({
      provider: "Etisalat by e&",
      service: "internet",
      plan: "eLife 500",
      fee: "389.00",
      currency: "AED",
      fee_period: "monthly",
      start_date: "2026-12-14",
      min_term_months: 12,
      end_date: "2027-12-14",
      notice_days: 30,
      auto_renews: true,
      early_termination_fee: "1500.00",
      account_last4: "4821",
    });
  });

  it("sends empty values as null and notices a change", () => {
    const saved = formFromContract(contract());
    const form = { ...saved, end_date: "", auto_renews: "", currency: "inr", notice_days: "x" };
    expect(isDirty(form, saved)).toBe(true);
    expect(toEditBody(form)).toMatchObject({
      end_date: null,
      auto_renews: null,
      currency: "INR",
      notice_days: "x",
    });
    expect(toEditBody({ ...saved, auto_renews: "no" }).auto_renews).toBe(false);
  });
});
