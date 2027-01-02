import { describe, expect, it } from "vitest";

import {
  aedFirst,
  daysUntil,
  dueLabel,
  hasFees,
  paidFromPath,
  parsePaidFrom,
  parseSummaries,
  quietMonths,
  todayIso,
  type CardDue,
} from "@/lib/accounts-summary";
import { formatMoney } from "@/lib/invoices";

const CARD = "6f1d1d6e-0c38-4a0b-9d0f-2c1f2b1a0001";
const BANK = "6f1d1d6e-0c38-4a0b-9d0f-2c1f2b1a0002";

const due = (overrides: Partial<CardDue> = {}): CardDue => ({
  statementId: "s1",
  statementDate: "2026-11-30",
  dueDate: "2026-12-25",
  currency: "AED",
  totalDue: "4210.50",
  totalDueAed: "4210.50",
  minimumDue: "210.00",
  minimumDueAed: "210.00",
  creditLimit: "30000.00",
  paid: "0.00",
  isPaid: false,
  ...overrides,
});

describe("parseSummaries", () => {
  it("reads every figure, keeping amounts as strings", () => {
    const parsed = parseSummaries({
      date_from: "2026-01-01",
      date_to: "2026-12-31",
      accounts: [
        {
          account_id: CARD,
          spend_aed: "1234.50",
          this_month_aed: "100.00",
          months: [{ month: "2026-11", spend_aed: "1234.50", income_aed: "0.00" }],
          balances: [],
          card_due: {
            statement_id: "s1",
            statement_date: "2026-11-30",
            due_date: "2026-12-25",
            currency: "AED",
            total_due: "4210.50",
            total_due_aed: "4210.50",
            minimum_due: "210.00",
            minimum_due_aed: "210.00",
            credit_limit: "30000.00",
            paid: "0.00",
            is_paid: false,
          },
          fees: { bank_aed: "52.50", interest_aed: "37.85", fx_aed: "0.00" },
          moved: [
            {
              account_id: BANK,
              name: "Demo Current ••1111",
              sent_aed: "0.00",
              received_aed: "4000.00",
              count: 1,
              cost_aed: "0.00",
            },
          ],
        },
        { spend_aed: "1.00" }, // no id: skipped
      ],
    });
    expect(parsed.dateFrom).toBe("2026-01-01");
    expect(parsed.accounts).toHaveLength(1);
    const [card] = parsed.accounts;
    expect(card.spendAed).toBe("1234.50");
    expect(card.months).toEqual([{ month: "2026-11", spendAed: "1234.50", incomeAed: "0.00" }]);
    expect(card.cardDue).toEqual(due());
    expect(card.fees).toEqual({ bankAed: "52.50", interestAed: "37.85", fxAed: "0.00" });
    expect(card.moved[0]).toMatchObject({ name: "Demo Current ••1111", receivedAed: "4000.00" });
  });

  it("copes with a bad body", () => {
    expect(parseSummaries(null)).toEqual({ dateFrom: "", dateTo: "", accounts: [] });
    const [bank] = parseSummaries({
      accounts: [{ account_id: BANK, balances: [{ month: "2026-11" }], card_due: null }],
    }).accounts;
    expect(bank.balances).toEqual([]);
    expect(bank.cardDue).toBeNull();
    expect(bank.spendAed).toBe("0.00");
  });
});

describe("parsePaidFrom", () => {
  it("reads the slices and skips bad ones", () => {
    const parsed = parsePaidFrom({
      date_from: "2026-01-01",
      date_to: "2026-12-31",
      items: [
        {
          key: CARD,
          name: "Demo Visa ••4242",
          account_type: "credit_card",
          amount: { aed: "500.00", display: null },
          invoices: 3,
          bank_rows: 1,
        },
        {
          key: "cash",
          name: "Cash",
          account_type: null,
          amount: { aed: "20.00", display: "5.45" },
        },
        { key: "broken", name: "No amount" },
      ],
    });
    expect(parsed.items).toEqual([
      {
        key: CARD,
        name: "Demo Visa ••4242",
        accountType: "credit_card",
        amount: { aed: "500.00", display: null },
        invoices: 3,
        bankRows: 1,
      },
      {
        key: "cash",
        name: "Cash",
        accountType: null,
        amount: { aed: "20.00", display: "5.45" },
        invoices: 0,
        bankRows: 0,
      },
    ]);
  });
});

describe("paidFromPath", () => {
  it("sends the Overview's filters", () => {
    expect(paidFromPath({ dateFrom: "", dateTo: "", country: "" })).toBe("/accounts/paid-from");
    expect(paidFromPath({ dateFrom: "2026-01-01", dateTo: "2026-02-01", country: "IN" })).toBe(
      "/accounts/paid-from?date_from=2026-01-01&date_to=2026-02-01&country=IN",
    );
    expect(
      paidFromPath({
        dateFrom: "",
        dateTo: "",
        country: "",
        excludeTransfers: true,
        excludeAccounts: ["unlinked"],
        excludeCategories: [],
        excludeMerchants: ["m1"],
      }),
    ).toBe(
      "/accounts/paid-from?exclude_transfers=true&exclude_account=unlinked&exclude_merchant=m1",
    );
  });
});

describe("aedFirst", () => {
  it("shows AED first with the account's own currency next to it", () => {
    expect(aedFirst("4210.50", "AED", "4210.50")).toBe("AED 4,210.50");
    expect(aedFirst("42000.00", "INR", "1848.00")).toBe("AED 1,848.00 · ₹42,000");
    expect(aedFirst("42000.00", "INR", null)).toBe("₹42,000");
    expect(aedFirst(null, "AED", null)).toBe(formatMoney(null, null));
  });
});

describe("due dates", () => {
  it("counts whole days", () => {
    expect(daysUntil("2026-12-25", "2026-12-22")).toBe(3);
    expect(daysUntil("2026-12-25", "2026-12-27")).toBe(-2);
    expect(daysUntil("2027-01-01", "2026-12-31")).toBe(1);
  });

  it("says how a payment stands", () => {
    expect(dueLabel(due(), "2026-12-22")).toBe("Due in 3 days");
    expect(dueLabel(due(), "2026-12-24")).toBe("Due tomorrow");
    expect(dueLabel(due(), "2026-12-25")).toBe("Due today");
    expect(dueLabel(due(), "2026-12-26")).toBe("Overdue by 1 day");
    expect(dueLabel(due(), "2026-12-28")).toBe("Overdue by 3 days");
    expect(dueLabel(due({ isPaid: true }), "2026-12-28")).toBe("Paid");
  });

  it("takes today on this device, not in UTC (S-36.10)", () => {
    const tz = process.env.TZ;
    process.env.TZ = "Asia/Dubai";
    try {
      // 01:00 in Dubai on 1 January is still 31 December in UTC.
      expect(todayIso(new Date("2026-12-31T21:00:00Z"))).toBe("2027-01-01");
      expect(todayIso(new Date("2026-12-31T19:59:00Z"))).toBe("2026-12-31");
    } finally {
      if (tz === undefined) delete process.env.TZ;
      else process.env.TZ = tz;
    }
  });
});

describe("empty states", () => {
  it("tells when there are no fees or no activity", () => {
    expect(hasFees({ bankAed: "0.00", interestAed: "0.00", fxAed: "0.00" })).toBe(false);
    expect(hasFees({ bankAed: "0.00", interestAed: "0.00", fxAed: "-1.20" })).toBe(true);
    expect(quietMonths([{ month: "2026-11", spendAed: "0.00", incomeAed: "0.00" }])).toBe(true);
    expect(quietMonths([{ month: "2026-11", spendAed: "5.00", incomeAed: "0.00" }])).toBe(false);
  });
});
