import { describe, expect, it } from "vitest";

import {
  amountBody,
  amountError,
  candidatesPath,
  invoiceTitle,
  leftLabel,
  linkBody,
  matchLabel,
  paidWithLabel,
  parseCandidates,
  parsePaidWith,
  parsePayments,
  paymentsHeading,
  paymentTypeLabel,
  paymentsPath,
  settled,
  txnAmount,
  txnTitle,
} from "@/lib/payments";

const invoice = {
  id: "i1",
  merchant: "Amazon",
  date: "2026-11-03",
  invoice_no: "INV-12",
  total: "300.00",
  currency: "AED",
  total_aed: "300.00",
  remaining: "0.00",
};
const txn = {
  id: "t1",
  statement_id: "s1",
  date: "2026-11-03",
  description: "AMAZON.AE",
  account: "ENBD Visa ••4821",
  amount: "450.00",
  currency: "AED",
  amount_aed: "450.00",
  remaining: "150.00",
};
const link = (id: string, status: string, allocated: string) => ({
  id,
  status,
  score: "0.650",
  allocated_amount: allocated,
  currency: "AED",
  invoice,
  txn,
});

describe("paths and bodies", () => {
  it("builds each side's paths", () => {
    expect(paymentsPath("invoice", "i 1")).toBe("/invoices/i%201/payments");
    expect(paymentsPath("txn", "t1")).toBe("/transactions/t1/payments");
    expect(candidatesPath("invoice", "i1", "  ")).toBe("/payment-links/candidates?invoice_id=i1");
    expect(candidatesPath("txn", "t1", " amazon & co ")).toBe(
      "/payment-links/candidates?txn_id=t1&q=amazon+%26+co",
    );
  });

  it("puts the ids on the right sides of a link", () => {
    expect(linkBody("invoice", "i1", "t1")).toEqual({ invoice_id: "i1", txn_id: "t1" });
    expect(linkBody("txn", "t1", "i1")).toEqual({ invoice_id: "i1", txn_id: "t1" });
  });
});

describe("parsePayments", () => {
  it("reads a transaction's links and suggestions", () => {
    const parsed = parsePayments("txn", {
      txn,
      payable: true,
      links: [link("l1", "user", "300.00"), { id: "broken" }],
      suggestions: [link("l2", "suggested", "450.00")],
    });
    expect(parsed?.txn?.remaining).toBe("150.00");
    expect(parsed?.invoice).toBeNull();
    expect(parsed?.payable).toBe(true);
    expect(parsed?.links.map((l) => [l.id, l.status, l.allocatedAmount])).toEqual([
      ["l1", "user", "300.00"],
    ]);
    expect(parsed?.suggestions[0].invoice.invoiceNo).toBe("INV-12");
  });

  it("says whether it is a refund", () => {
    expect(parsePayments("invoice", { invoice, refund: true })?.refund).toBe(true);
    expect(parsePayments("txn", { txn })?.refund).toBe(false);
  });

  it("reads an invoice's, and refuses a body of the wrong side", () => {
    expect(parsePayments("invoice", { invoice, payable: true })?.invoice?.merchant).toBe("Amazon");
    expect(parsePayments("invoice", { txn })).toBeNull();
    expect(parsePayments("txn", null)).toBeNull();
  });
});

describe("parseCandidates", () => {
  it("reads the other side of the one searching", () => {
    const body = {
      invoices: [{ invoice, score: "0.700" }],
      transactions: [{ txn, score: null }],
    };
    expect(parseCandidates("txn", body)).toEqual([
      expect.objectContaining({ side: "invoice", score: "0.700" }),
    ]);
    expect(parseCandidates("invoice", body)).toEqual([
      expect.objectContaining({ side: "txn", score: null }),
    ]);
    expect(parseCandidates("invoice", {})).toEqual([]);
  });
});

describe("labels", () => {
  it("heads the panel for a payment or a refund", () => {
    expect(paymentsHeading("invoice", false)).toBe("Paid with");
    expect(paymentsHeading("txn", false)).toBe("Invoices paid");
    expect(paymentsHeading("invoice", true)).toBe("Refunded to");
    expect(paymentsHeading("txn", true)).toBe("Refund for");
  });

  it("names each side", () => {
    const i = parsePayments("invoice", { invoice })!.invoice!;
    const t = parsePayments("txn", { txn })!.txn!;
    expect(invoiceTitle(i)).toBe("Amazon · 3 Nov 2026 · #INV-12");
    expect(invoiceTitle({ ...i, merchant: null, date: null, invoiceNo: null })).toBe(
      "Unknown merchant",
    );
    expect(txnTitle(t)).toBe("AMAZON.AE · 3 Nov 2026 · ENBD Visa ••4821");
    expect(txnAmount({ ...t, currency: "INR", amount: "4799.00", amountAed: "210.45" })).toBe(
      "AED 210.45 · ₹4,799",
    );
  });

  it("says what is left", () => {
    expect(leftLabel("txn", "150.00", "AED")).toBe("AED 150.00 left");
    expect(leftLabel("txn", "0.00", "AED")).toBe("Fully linked");
    expect(leftLabel("invoice", "150.00", "AED")).toBe("AED 150.00 unpaid");
    expect(leftLabel("invoice", "0.00", "AED")).toBe("Fully paid");
    expect(leftLabel("invoice", "-0.48", "USD")).toBe("USD 0.48 over");
    expect(leftLabel("txn", null, "AED")).toBeNull();
    expect(leftLabel("invoice", "0.00", "AED", true)).toBe("Fully refunded");
    expect(leftLabel("invoice", "50.00", "AED", true)).toBe("AED 50.00 not refunded");
    expect(leftLabel("txn", "0.00", "AED", true)).toBe("Fully linked");
    expect(settled("0.00")).toBe(true);
    expect(settled("-1.00")).toBe(true);
    expect(settled("0.01")).toBe(false);
    expect(settled(null)).toBe(false);
  });

  it("shows a score as a match percentage, and none for zero", () => {
    expect(matchLabel("0.916")).toBe("92% match");
    expect(matchLabel("0")).toBeNull();
    expect(matchLabel(null)).toBeNull();
  });
});

describe("amounts", () => {
  it("takes a positive amount with up to 2 decimals", () => {
    expect(amountError("150")).toBeNull();
    expect(amountError(" 1,150.5 ")).toBeNull();
    expect(amountBody(" 1,150.5 ")).toEqual({ allocated_amount: "1150.5" });
    expect(amountError("0")).toBe("Enter an amount above zero.");
    expect(amountError("1.234")).toBe("Enter an amount like 150 or 150.50.");
    expect(amountError("-5")).toBe("Enter an amount like 150 or 150.50.");
    expect(amountError("abc")).toBe("Enter an amount like 150 or 150.50.");
  });
});

describe('"Paid with" (S-28.3)', () => {
  it("reads the payments, dropping entries without an account", () => {
    expect(
      parsePaidWith([
        { account: "Travel card ••4821", on: "2026-11-03" },
        { account: "Salary ••1234", on: null },
        { account: "", on: "2026-11-03" },
        null,
      ]),
    ).toEqual([
      { account: "Travel card ••4821", on: "2026-11-03" },
      { account: "Salary ••1234", on: null },
    ]);
    expect(parsePaidWith(undefined)).toEqual([]);
  });

  it("names one, two or three payments", () => {
    const card = { account: "Travel card ••4821", on: "2026-11-03" };
    const bank = { account: "Salary ••1234", on: "2026-11-04" };
    expect(paidWithLabel([])).toBeNull();
    expect(paidWithLabel([card])).toBe("Travel card ••4821 on 3 Nov 2026");
    expect(paidWithLabel([card, bank])).toBe(
      "Travel card ••4821 on 3 Nov 2026 and Salary ••1234 on 4 Nov 2026",
    );
    expect(paidWithLabel([card, bank, { account: "Wallet", on: null }])).toBe(
      "Travel card ••4821 on 3 Nov 2026, Salary ••1234 on 4 Nov 2026 and Wallet",
    );
  });

  it("labels the payment type an admin sees", () => {
    expect(paymentTypeLabel("card")).toBe("Card");
    expect(paymentTypeLabel("bank")).toBe("Bank");
    expect(paymentTypeLabel(null)).toBeNull();
    expect(paymentTypeLabel("other")).toBeNull();
  });
});
