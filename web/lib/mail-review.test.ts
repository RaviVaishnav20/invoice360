import { describe, expect, it } from "vitest";

import {
  allTicked,
  amountText,
  applyDecision,
  applyTicks,
  batches,
  decisionLabel,
  importFailed,
  emailCount,
  nextStep,
  parseBroughtBack,
  parseSenderRuleSet,
  toProcess,
  toSkip,
  visibleRows,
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
  customDatesError,
  localToday,
  parsePresets,
  parseSession,
  previewKind,
  rowsOf,
  selectAllFrom,
  stillWorking,
  tickBatches,
  toggleAll,
  NEW_FILTERS,
  parseNew,
  viewFromParams,
  waitingCount,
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
    decidedBy: null,
    groupLeadId: null,
    markers: [],
    importStatus: null,
    importError: null,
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

  it("reads a search's own start date (S-34.20)", () => {
    const found = parsePresets({
      presets: [
        { key: "airline_emails", label: "Airline emails since 2017", since: "2017-01-01" },
        { key: "travel", label: "Travel", since: null },
      ],
    });
    expect(found.presets).toEqual([
      { key: "airline_emails", label: "Airline emails since 2017", since: "2017-01-01" },
      { key: "travel", label: "Travel" },
    ]);
  });

  it("knows when to check again", () => {
    const base = parseSession({ status: "ready", page_no: 1, label_status: "done" });
    expect(stillWorking(base, "done", false)).toBe(false);
    // The first page on its way, or failed.
    expect(stillWorking({ ...base, pageNo: 0, status: "loading" }, null, false)).toBe(true);
    expect(
      stillWorking({ ...base, status: "failed", pageNo: 0, labelStatus: null }, null, false),
    ).toBe(false);
    // The page in view still being read; the next page loading ahead alone isn't watched.
    expect(stillWorking(base, "pending", false)).toBe(true);
    expect(stillWorking({ ...base, status: "loading" }, "done", false)).toBe(false);
    // "Next 50" asked, until the next page arrives or fails.
    expect(stillWorking({ ...base, status: "loading" }, "done", true)).toBe(true);
    expect(stillWorking({ ...base, status: "failed" }, "done", true)).toBe(false);
  });

  it("reads the page in view and the page's own quick read", () => {
    const session = parseSession({ status: "loading", page_no: 3, current_page: 2 });
    expect(session).toMatchObject({ pageNo: 3, currentPage: 2 });
    expect(parseSession({}).currentPage).toBe(1);
    const page = parsePage({ session: {}, page: 2, label_status: "failed", reviewed: 100 });
    expect(page).toMatchObject({ page: 2, labelStatus: "failed", reviewed: 100 });
    expect(parseEmail({ decision: "skipped", decided_by: "sender_rule" })).toMatchObject({
      decision: "skipped",
      decidedBy: "sender_rule",
    });
    expect(parseEmail({ decision: "maybe", decided_by: "robot" })).toMatchObject({
      decision: null,
      decidedBy: null,
    });
  });

  it("reads sender rule answers", () => {
    expect(
      parseSenderRuleSet({
        rule: { id: "r1", sender: "orders@noon.com", rule: "always_process" },
        changed: ["a", 3, "b"],
      }),
    ).toEqual({
      rule: { id: "r1", sender: "orders@noon.com", rule: "always_process" },
      changed: ["a", "b"],
    });
    expect(parseBroughtBack({ brought_back: ["a"] })).toEqual(["a"]);
    expect(parseBroughtBack(null)).toEqual([]);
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

  it("sums up the progress", () => {
    const session = parseSession({
      status: "ready",
      page_no: 3,
      current_page: 3,
      estimate: 1240,
      has_more: true,
    });
    expect(pageSummary(session, 3, 150)).toBe("Page 3 of ~25 · 150 of ~1,240 reviewed");
    expect(pageSummary({ ...session, estimate: null }, 1, 50)).toBe(
      "Page 1 of at least 4 · 50 reviewed",
    );
    // Gmail's estimate is below what was read: no "of" for the emails, "at least" for the pages.
    expect(pageSummary({ ...session, estimate: 100 }, 3, 120)).toBe(
      "Page 3 of at least 4 · 120 reviewed",
    );
    // Every page loaded: the count is exact, also when looking at an earlier page.
    expect(pageSummary({ ...session, hasMore: false, estimate: 127 }, 2, 100)).toBe(
      "Page 2 of 3 · 100 of ~127 reviewed",
    );
    expect(emailCount(1)).toBe("1 email");
    expect(emailCount(1240)).toBe("1,240 emails");
  });
});

describe("decisions", () => {
  const emails = [
    email("inv", { kind: "invoice", ticked: true, groupLeadId: "inv" }),
    email("ship", { kind: "shipping_update", groupLeadId: "inv" }),
    email("promo", { kind: "promotion" }),
    email("done", { kind: "invoice", ticked: true, decision: "processed", decidedBy: "user" }),
    email("gone", { kind: "otp", decision: "skipped", decidedBy: "user" }),
  ];

  it("processes the ticked leads and skips everything else open, group members too", () => {
    expect(toProcess(rowsOf(emails))).toEqual(["inv"]);
    expect(toSkip(emails)).toEqual(["ship", "promo"]);
  });

  it("hides skipped rows and promotions unless they're shown", () => {
    const rows = rowsOf(emails);
    expect(visibleRows(rows, false).map((r) => r.lead.id)).toEqual(["inv", "done"]);
    expect(visibleRows(rows, true)).toHaveLength(4);
  });

  it("keeps a ticked, processed or not yet labelled promotion on screen", () => {
    const rows = rowsOf([
      email("ticked", { kind: "promotion", ticked: true }),
      email("done", { kind: "promotion", ticked: true, decision: "processed" }),
      email("unread"),
    ]);
    expect(visibleRows(rows, false)).toHaveLength(3);
  });

  it("applies a decision and its undo", () => {
    const skipped = applyDecision(emails, ["promo"], "skip", "sender_rule");
    expect(skipped[2]).toMatchObject({
      decision: "skipped",
      decidedBy: "sender_rule",
      ticked: false,
    });
    const processed = applyDecision(emails, ["inv"], "process");
    expect(processed[0]).toMatchObject({ decision: "processed", decidedBy: "user", ticked: true });
    const back = applyDecision(skipped, ["promo"], "unskip");
    expect(back[2]).toMatchObject({ decision: null, decidedBy: null, ticked: false });
    expect(back[1]).toBe(emails[1]); // untouched
  });

  it("labels a decided row", () => {
    expect(decisionLabel(emails[3])).toBe("Queued");
    expect(decisionLabel({ ...emails[3], markers: ["already_imported"] })).toBeNull();
    // An always-process sender's statement (S-32.2).
    expect(decisionLabel({ ...emails[3], decidedBy: "sender_rule" })).toBe("Queued by sender rule");
    expect(decisionLabel(emails[4])).toBe("Skipped");
    expect(decisionLabel({ ...emails[4], decidedBy: "sender_rule" })).toBe(
      "Skipped by sender rule",
    );
    expect(decisionLabel(emails[0])).toBeNull();
  });

  it("shows a failed import, which can be tried again (REVIEW H3)", () => {
    const failed = { ...emails[3], importStatus: "failed" as const, importError: "Gmail failed" };
    expect(importFailed(failed)).toBe(true);
    expect(decisionLabel(failed)).toBe("Import failed");
    expect(importFailed({ ...emails[3], importStatus: "queued" })).toBe(false);
    expect(importFailed({ ...emails[4], importStatus: "failed" })).toBe(false);

    const sent = { ...failed, decidedBy: "sender_rule" as const };
    const [again] = applyDecision([sent], [sent.id], "process");
    expect(again).toMatchObject({
      decision: "processed",
      decidedBy: "sender_rule",
      importStatus: "queued",
      importError: null,
    });
    expect(decisionLabel(again)).toBe("Queued by sender rule");
  });

  it("reads an email's import", () => {
    expect(
      parseEmail({ decision: "processed", import_status: "failed", import_error: "No access" }),
    ).toMatchObject({ importStatus: "failed", importError: "No access" });
    expect(parseEmail({ import_status: "odd" })).toMatchObject({
      importStatus: null,
      importError: null,
    });
  });

  it("splits ids into calls the API accepts", () => {
    const ids = Array.from({ length: 230 }, (_, i) => `e${i}`);
    expect(batches(ids).map((b) => b.length)).toEqual([100, 100, 30]);
    expect(batches([])).toEqual([]);
  });
});

describe("next 50", () => {
  const base = parseSession({
    status: "ready",
    page_no: 1,
    current_page: 1,
    has_more: true,
    label_status: "done",
  });

  it("shows a page loaded ahead at once", () => {
    expect(nextStep({ ...base, pageNo: 2 })).toBe("advance");
    expect(nextStep({ ...base, pageNo: 2, status: "loading" })).toBe("advance");
  });

  it("waits for a page on its way, or for the page in view to be read", () => {
    expect(nextStep({ ...base, status: "loading" })).toBe("wait");
    expect(nextStep({ ...base, labelStatus: "pending" })).toBe("wait");
  });

  it("asks for the page when loading ahead failed or didn't start", () => {
    expect(nextStep({ ...base, status: "failed" })).toBe("fetch");
    expect(nextStep(base)).toBe("fetch");
  });

  it("stops after the last page", () => {
    expect(nextStep({ ...base, hasMore: false })).toBe("done");
  });
});

describe("new from Gmail (S-32.3)", () => {
  it("reads the view from the address", () => {
    expect(viewFromParams(new URLSearchParams("view=new"))).toBe("new");
    expect(viewFromParams(new URLSearchParams(""))).toBe("search");
    expect(viewFromParams(new URLSearchParams("view=other"))).toBe("search");
  });

  it("parses the list and whether a quick read is running", () => {
    const parsed = parseNew({ messages: [{ id: "a", ticked: true }], label_pending: true });
    expect(parsed.labelPending).toBe(true);
    expect(parsed.emails.map((e) => [e.id, e.ticked])).toEqual([["a", true]]);
    expect(parseNew(null)).toEqual({ emails: [], labelPending: false });
  });

  it("counts the rows waiting for a decision, a group once", () => {
    const rows = rowsOf([
      email("a"),
      email("b", { groupLeadId: "b" }),
      email("c", { groupLeadId: "b" }),
      email("d", { decision: "processed" }),
      email("e", { decision: "skipped" }),
      email("f", { kind: "promotion" }),
    ]);
    expect(waitingCount(rows)).toBe(2);
  });

  it("has no New chip inside the New view", () => {
    expect(NEW_FILTERS.map((f) => f.key)).not.toContain("new");
    expect(NEW_FILTERS[0].key).toBe("all");
  });
});

describe("custom dates (S-34.30)", () => {
  const today = "2026-12-28";

  it("accepts a range, a single day and a range ending in the future", () => {
    expect(customDatesError("2026-03-01", "2026-04-30", today)).toBeNull();
    expect(customDatesError(today, today, today)).toBeNull();
    expect(customDatesError("2026-12-01", "2027-01-31", today)).toBeNull();
  });

  it("says what is wrong, in the API's words", () => {
    expect(customDatesError("", "2026-04-30", today)).toBe("Choose the from and to dates.");
    expect(customDatesError("2026-03-01", "", today)).toBe("Choose the from and to dates.");
    expect(customDatesError("2026-05-01", "2026-04-30", today)).toBe(
      "The from date must be on or before the to date.",
    );
    expect(customDatesError("2026-12-29", "2026-12-30", today)).toBe(
      "The from date can't be in the future.",
    );
  });

  it("takes today from this device's clock, not UTC", () => {
    // 01:30 on 1 Jan in this device's time zone, whatever UTC says.
    expect(localToday(new Date(2027, 0, 1, 1, 30))).toBe("2027-01-01");
    expect(localToday(new Date(2026, 8, 5))).toBe("2026-09-05");
  });
});
