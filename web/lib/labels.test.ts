import { describe, expect, it } from "vitest";

import { statusChip } from "./upload";
import { categoryLabel, invoiceStatusLabel } from "./invoices";
import { TABS } from "./nav";
import { categoryName } from "./overview";
import { categoryLabel as recurringCategory } from "./recurring";
import { MATCH_LABELS, channelLabel } from "./transactions";
import { deleteQuestion } from "./batches";

// S-35.8: plain words. Only what is shown changes; the stored values stay as they are.
describe("plain labels", () => {
  it("says Done for a processed document, on chips and in the status filter", () => {
    expect(statusChip("processed").label).toBe("Done");
    expect(invoiceStatusLabel("processed")).toBe("Done");
  });

  it("says No invoice and Not counted for a bank row's match", () => {
    expect(MATCH_LABELS.statement_only).toBe("No invoice");
    expect(MATCH_LABELS.excluded).toBe("Not counted");
  });

  it("says Card machine for a POS payment, and keeps the other channels' acronyms", () => {
    expect(channelLabel("pos")).toBe("Card machine");
    expect(channelLabel("POS")).toBe("Card machine");
    expect(channelLabel("upi")).toBe("UPI");
  });

  it("calls a batch an upload", () => {
    expect(deleteQuestion({ total: 1, invoiceCount: 0 })).toMatch(/^Delete this upload\?/);
  });

  it("names the accounts tab Accounts", () => {
    expect(TABS.find((t) => t.href === "/accounts")?.label).toBe("Accounts");
  });
});

describe("one set of category names", () => {
  it("gives the Invoices list and the Overview the same names", () => {
    for (const name of ["Groceries", "Home and garden", "Eating out", null]) {
      expect(categoryLabel(name)).toBe(categoryName(name));
      expect(recurringCategory(name)).toBe(categoryName(name));
    }
    expect(categoryLabel(null)).toBe("Uncategorised");
  });
});
