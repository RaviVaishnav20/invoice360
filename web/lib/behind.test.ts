import { describe, expect, it } from "vitest";

import {
  accountSelector,
  behindHref,
  behindLabel,
  categorySelector,
  cleanSelector,
  countrySelector,
  fixLabel,
  merchantSelector,
  parseRowCounts,
  slotLabel,
  slotSelector,
  type BehindContext,
} from "@/lib/behind";
import { NO_EXCLUSIONS } from "@/lib/exclusions";

const CONTEXT: BehindContext = {
  ...NO_EXCLUSIONS,
  dateFrom: "2026-01-01",
  dateTo: "2026-12-31",
  country: "",
};
const INVOICES_ONLY = { invoices: 3, bankRows: 0 };
const BANK_ONLY = { invoices: 0, bankRows: 2 };
const MIXED = { invoices: 1, bankRows: 4 };
const NOTHING = { invoices: 0, bankRows: 0 };

describe("selectors", () => {
  it("names every kind of category row", () => {
    expect(categorySelector({ id: "c1", cashUnaccounted: false }, null)).toBe("category:c1");
    expect(categorySelector({ id: null, cashUnaccounted: false }, null)).toBe("category:none");
    expect(categorySelector({ id: null, cashUnaccounted: true }, null)).toBe("category:cash");
    // Drilled into c1: its own row is the spend sitting on it.
    expect(categorySelector({ id: "c1", cashUnaccounted: false }, "c1")).toBe("category:c1:own");
    expect(categorySelector({ id: "c2", cashUnaccounted: false }, "c1")).toBe("category:c2");
  });

  it("names merchants, countries and accounts", () => {
    expect(merchantSelector({ id: "m1", name: "Carrefour" })).toBe("merchant:m1");
    expect(merchantSelector({ id: null, name: "Emarat" })).toBe("merchant:name:Emarat");
    expect(merchantSelector({ id: null, name: null })).toBe("merchant:unknown");
    expect(countrySelector("AE")).toBe("country:AE");
    expect(countrySelector(null)).toBe("country:unknown");
    expect(accountSelector("unlinked")).toBe("account:unlinked");
  });
});

describe("behindHref", () => {
  const params = (href: string | null) => new URLSearchParams((href ?? "").split("?")[1]);

  it("opens the invoices, keeping the range, country and exclusions", () => {
    const href = behindHref(
      "merchant:unknown",
      INVOICES_ONLY,
      { ...CONTEXT, country: "AE", excludeTransfers: true, excludeAccounts: ["a1"] },
      false,
    );
    expect(href?.startsWith("/invoices?")).toBe(true);
    const query = params(href);
    expect(query.get("behind")).toBe("merchant:unknown");
    expect(query.get("from")).toBe("2026-01-01");
    expect(query.get("to")).toBe("2026-12-31");
    expect(query.get("country")).toBe("AE");
    expect(query.get("no-transfers")).toBe("1");
    expect(query.getAll("no-account")).toEqual(["a1"]);
  });

  it("opens Transactions for bank and card rows only", () => {
    const href = behindHref(`category:transfers`, BANK_ONLY, CONTEXT, false);
    expect(href?.startsWith("/accounts/transactions?")).toBe(true);
    expect(params(href).get("behind")).toBe("category:transfers");
  });

  it("opens the invoices for a mixed row", () => {
    expect(behindHref("category:none", MIXED, CONTEXT, false)).toMatch(/^\/invoices\?/);
  });

  it("has no Transactions link while viewing as a user", () => {
    expect(behindHref("category:t", BANK_ONLY, CONTEXT, true)).toBeNull();
    expect(behindHref("category:t", INVOICES_ONLY, CONTEXT, true)).toMatch(/^\/invoices\?/);
  });

  it("links nowhere when nothing is behind a row", () => {
    expect(behindHref("country:AE", NOTHING, CONTEXT, false)).toBeNull();
  });
});

describe("fixLabel", () => {
  it("counts everything a missing-value row opens", () => {
    expect(fixLabel("merchant:unknown", MIXED, false)).toBe("5 to fix");
    expect(fixLabel("category:none", BANK_ONLY, false)).toBe("2 to fix");
    expect(fixLabel("country:unknown", INVOICES_ONLY, false)).toBe("3 to fix");
    expect(fixLabel("account:unlinked", INVOICES_ONLY, false)).toBe("3 to fix");
  });

  it("says nothing for other rows, empty rows and the admin", () => {
    expect(fixLabel("merchant:m1", MIXED, false)).toBeNull();
    expect(fixLabel("category:none", NOTHING, false)).toBeNull();
    expect(fixLabel("merchant:unknown", MIXED, true)).toBeNull();
  });

  it("doesn't ask to fix invoices still waiting for their statement (S-35.8)", () => {
    expect(fixLabel("account:awaiting", INVOICES_ONLY, false)).toBeNull();
  });
});

describe("behindLabel", () => {
  it("reads as the chip", () => {
    expect(behindLabel("merchant:unknown", null)).toBe("Merchant: Unknown");
    expect(behindLabel("merchant:m1", "Carrefour")).toBe("Merchant: Carrefour");
    expect(behindLabel("merchant:name:Emarat: Al Quoz", null)).toBe("Merchant: Emarat: Al Quoz");
    expect(behindLabel("category:none", null)).toBe("Category: Uncategorised");
    expect(behindLabel("category:cash", null)).toBe("Category: Cash (unaccounted)");
    expect(behindLabel("category:c1:own", "Groceries")).toBe("Category: Groceries");
    expect(behindLabel("country:AE", null)).toBe("Country: UAE");
    expect(behindLabel("country:unknown", null)).toBe("Country: Unknown");
    expect(behindLabel("account:cash", null)).toBe("Paid from: Cash");
    expect(behindLabel("account:unlinked", null)).toBe("Paid from: Not linked to an account");
    expect(behindLabel("account:awaiting", null)).toBe("Paid from: No statement yet");
    expect(behindLabel("account:a1", "ENBD Visa ••4821")).toBe("Paid from: ENBD Visa ••4821");
  });
});

describe("parsing", () => {
  it("keeps only known selectors", () => {
    expect(cleanSelector(" merchant:unknown ")).toBe("merchant:unknown");
    expect(cleanSelector("planet:mars")).toBe("");
    expect(cleanSelector("merchant:")).toBe("");
    expect(cleanSelector(null)).toBe("");
  });

  it("reads counts, defaulting bad ones to 0", () => {
    expect(parseRowCounts({ invoices: 2, bank_rows: 5 })).toEqual({ invoices: 2, bankRows: 5 });
    expect(parseRowCounts({ invoices: -1, bank_rows: "3" })).toEqual({ invoices: 0, bankRows: 0 });
  });
});

describe("an Insights heatmap cell (S-34.17)", () => {
  it("names a cell", () => {
    expect(slotSelector(5, 2)).toBe("when:5:2");
    expect(slotLabel(5, 2)).toBe("Fridays, days 8–14");
    expect(slotLabel(7, 4)).toBe("Sundays, days 22–31");
    expect(slotLabel(8, 1)).toBeNull();
    expect(slotLabel(1, 5)).toBeNull();
  });

  it("is a selector the lists take, with its chip", () => {
    expect(cleanSelector("when:1:4")).toBe("when:1:4");
    expect(cleanSelector("when:8:1")).toBe("");
    expect(cleanSelector("when:1:5")).toBe("");
    expect(cleanSelector("when:1")).toBe("");
    expect(behindLabel("when:5:1", null)).toBe("When: Fridays, days 1–7");
    expect(behindHref("when:5:1", { invoices: 1, bankRows: 0 }, CONTEXT, false)).toBe(
      "/invoices?behind=when%3A5%3A1&from=2026-01-01&to=2026-12-31",
    );
  });
});
