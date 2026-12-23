import { describe, expect, it } from "vitest";

import {
  allTicked,
  amountText,
  applyTicks,
  attachmentUrl,
  detailText,
  filterCounts,
  filterRows,
  initials,
  kindLabel,
  mainAttachment,
  pageSummary,
  parseEmail,
  parsePage,
  parsePresets,
  parseSession,
  previewKind,
  rowsOf,
  selectAllFrom,
  stillWorking,
  tickBatches,
  toggleAll,
  type Email,
} from "./mail-review";

function email(id: string, fields: Partial<Email> & { kind?: string } = {}): Email {
  const { kind, ...rest } = fields;
  return {
    id,
    fromName: "Noon",
    fromEmail: "orders@noon.com",
    subject: `Subject ${id}`,
    sentAt: "2026-11-02T10:00:00Z",
    snippet: "Your order",
    attachments: [],
    label: kind
      ? {
          kind,
          merchant: "noon",
          amount: "129.5",
          currency: "AED",
          keyDetail: null,
          reason: "r",
          confidence: "high",
        }
      : null,
    ticked: false,
    decision: null,
    groupLeadId: null,
    markers: [],
    ...rest,
  };
}

describe("parsing", () => {
  it("reads a page of the API", () => {
    const page = parsePage({
      session: {
        id: "s1",
        account_id: "a1",
        preset: "all_bills",
        date_range: "12m",
        status: "ready",
        page_no: 1,
        estimate: 1240,
        has_more: true,
        error: null,
        label_status: "done",
      },
      page: 1,
      messages: [
        {
          id: "m1",
          from_name: "Emirates",
          from_email: "do-not-reply@emirates.com",
          subject: "Your booking",
          sent_at: "2026-11-02T10:00:00Z",
          snippet: "PNR",
          attachments: [
            { filename: "e-ticket.pdf", mime_type: "application/pdf", size: 9, encrypted: true },
          ],
          label: {
            kind: "flight_booking",
            merchant: "Emirates",
            amount: "2450.00",
            currency: "AED",
            key_detail: "DXB → BOM",
            reference: "ABC123",
            reason: "Booking",
            confidence: "high",
          },
          ticked: true,
          decision: null,
          group_key: "ABC123",
          group_lead_id: "m1",
          markers: ["matches_invoice", "bogus"],
        },
      ],
    });
    expect(page.session).toMatchObject({ status: "ready", estimate: 1240, labelStatus: "done" });
    const [m] = page.emails;
    expect(m.attachments[0]).toEqual({
      filename: "e-ticket.pdf",
      mimeType: "application/pdf",
      size: 9,
      encrypted: true,
    });
    expect(m.label?.keyDetail).toBe("DXB → BOM");
    expect(m.markers).toEqual(["matches_invoice"]);
    expect(m.groupLeadId).toBe("m1");
  });

  it("is safe with missing or odd fields", () => {
    expect(parseSession(null)).toMatchObject({ status: "loading", pageNo: 0, labelStatus: null });
    expect(parseEmail({ id: "x", label: null })).toMatchObject({ label: null, attachments: [] });
    expect(parsePresets({ presets: [{ key: "travel", label: "Travel" }, {}] })).toEqual({
      presets: [{ key: "travel", label: "Travel" }],
      dateRanges: [],
    });
  });

  it("knows when to check again", () => {
    const base = parseSession({ status: "ready", page_no: 1, label_status: "done" });
    expect(stillWorking(base)).toBe(false);
    expect(stillWorking({ ...base, status: "loading" })).toBe(true);
    expect(stillWorking({ ...base, labelStatus: "pending" })).toBe(true);
    expect(stillWorking({ ...base, status: "failed", pageNo: 0, labelStatus: null })).toBe(false);
  });
});

describe("rows", () => {
  it("shows a group as its lead, in the place of its first email", () => {
    const emails = [
      email("ship", { kind: "shipping_update", groupLeadId: "inv" }),
      email("solo", { kind: "receipt" }),
      email("inv", { kind: "invoice", groupLeadId: "inv" }),
      email("pay", { kind: "payment_confirmation", groupLeadId: "inv" }),
    ];
    const rows = rowsOf(emails);
    expect(rows.map((r) => [r.lead.id, r.others.map((o) => o.id)])).toEqual([
      ["inv", ["ship", "pay"]],
      ["solo", []],
    ]);
  });

  it("treats a lead missing from the page as no group", () => {
    expect(rowsOf([email("a", { groupLeadId: "gone" })])).toHaveLength(1);
  });
});

describe("filters", () => {
  const emails = [
    email("inv", { kind: "invoice" }),
    email("ship", { kind: "shipping_update", groupLeadId: "inv" }),
    email("flight", { kind: "flight_booking", markers: ["already_imported"] }),
    email("pay", { kind: "payment_confirmation" }),
    email("top", { kind: "wallet_topup" }),
    email("stmt", { kind: "statement" }),
    email("track", { kind: "shipping_update" }),
    email("otp", { kind: "otp" }),
    email("promo", { kind: "promotion", decision: "skipped" }),
    email("unread"),
  ];
  const rows = rowsOf(emails);

  it("counts each row once, by its lead's kind", () => {
    expect(filterCounts(rows)).toEqual({
      all: 9,
      bills: 1,
      travel: 1,
      payments: 2,
      statements: 1,
      orders: 1,
      not_bills: 2,
      new: 7,
    });
  });

  it("shows unlabelled emails under All and New only", () => {
    expect(filterRows(rows, "all").map((r) => r.lead.id)).toContain("unread");
    expect(filterRows(rows, "not_bills").map((r) => r.lead.id)).toEqual(["otp", "promo"]);
    expect(filterRows(rows, "new").map((r) => r.lead.id)).not.toContain("flight");
  });
});

describe("selection", () => {
  it("ticks every open row in a filter, then unticks them", () => {
    const rows = rowsOf([
      email("a", { ticked: true }),
      email("b"),
      email("c", { decision: "processed" }),
      email("d", { groupLeadId: "b" }),
    ]);
    expect(allTicked(rows)).toBe(false);
    expect(toggleAll(rows)).toEqual({ ticked: ["b"], unticked: [] });

    const ticked = rowsOf(
      applyTicks(
        rows.map((r) => r.lead),
        { ticked: ["b"], unticked: [] },
      ),
    );
    expect(allTicked(ticked)).toBe(true);
    expect(toggleAll(ticked)).toEqual({ ticked: [], unticked: ["a", "b"] });
  });

  it("selects all from one sender", () => {
    const rows = rowsOf([
      email("a"),
      email("b", { fromEmail: "Orders@Noon.com", ticked: true }),
      email("c", { fromEmail: "x@amazon.ae" }),
      email("d", { decision: "skipped" }),
    ]);
    expect(selectAllFrom(rows, "orders@noon.com")).toEqual({ ticked: ["a"], unticked: [] });
  });

  it("splits large changes into calls of 100", () => {
    const ids = Array.from({ length: 150 }, (_, i) => `t${i}`);
    const batches = tickBatches({ ticked: ids, unticked: ["u1"] });
    expect(batches.map((b) => b.ticked.length + b.unticked.length)).toEqual([100, 51]);
    expect(batches[1].unticked).toEqual(["u1"]);
    expect(tickBatches({ ticked: [], unticked: [] })).toEqual([]);
  });
});

describe("what a row shows", () => {
  it("makes initials from the name or the address", () => {
    expect(initials(email("a", { fromName: "Emirates Airline" }))).toBe("EA");
    expect(initials(email("a", { fromName: "noon" }))).toBe("NO");
    expect(initials(email("a", { fromName: null, fromEmail: "dewa.bills@dewa.gov.ae" }))).toBe(
      "DB",
    );
    expect(initials(email("a", { fromName: "  - ", fromEmail: null }))).toBe("?");
  });

  it("labels kinds and amounts", () => {
    expect(kindLabel(email("a", { kind: "flight_booking" }))).toBe("Flight");
    expect(kindLabel(email("a"))).toBeNull();
    expect(amountText(email("a", { kind: "invoice" }))).toBe("AED 129.50");
    expect(amountText(email("a"))).toBeNull();
  });

  it("picks the detail line and the attachment", () => {
    const e = email("a", {
      kind: "invoice",
      attachments: [
        { filename: "logo.png", mimeType: "image/png", size: 5, encrypted: null },
        { filename: "bill.pdf", mimeType: "application/pdf", size: 5, encrypted: false },
      ],
    });
    expect(detailText(e)).toBe("Your order");
    expect(detailText({ ...e, label: { ...e.label!, keyDetail: "Order #42" } })).toBe("Order #42");
    expect(detailText(email("b", { snippet: null }))).toBe("");
    expect(mainAttachment(e)?.index).toBe(1);
    expect(mainAttachment(email("c"))).toBeNull();
  });

  it("knows what the preview can show", () => {
    const pdf = { filename: "a.pdf", mimeType: "application/pdf", size: 5, encrypted: false };
    expect(previewKind(pdf)).toBe("pdf");
    expect(previewKind({ ...pdf, encrypted: true })).toBe("locked");
    expect(previewKind({ ...pdf, mimeType: "image/jpeg" })).toBe("image");
    expect(previewKind({ ...pdf, mimeType: "text/html" })).toBe("none");
    expect(previewKind({ ...pdf, size: 11 * 1024 * 1024 })).toBe("none");
    expect(attachmentUrl("m 1", 0)).toBe("/api/mail/messages/m%201/attachments/0");
  });

  it("sums up the page", () => {
    const session = parseSession({ status: "ready", page_no: 1, estimate: 1240 });
    expect(pageSummary(session, 50)).toBe("50 emails · ~1,240 found");
    expect(pageSummary({ ...session, estimate: null }, 1)).toBe("1 email");
  });
});
