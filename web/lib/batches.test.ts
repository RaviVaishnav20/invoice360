import { describe, expect, it } from "vitest";

import {
  DOCUMENTS_SHOWN,
  shownGroups,
  applyEventToBatches,
  changesMerges,
  countChips,
  deleteQuestion,
  changesSplits,
  documentNote,
  failedReason,
  finishedCount,
  groupByStatus,
  isRunning,
  mergeTargets,
  mergedNote,
  parseBatchDetail,
  PAUSED_REASON,
  parseBatchList,
  progressStart,
  retryLabel,
  secondsLeft,
  timeLeftLabel,
  sourceLabel,
  suggestionQuestion,
  type BatchSummary,
} from "./batches";
import type { StatusEvent } from "./events";
import type { RecentDocument } from "./upload";

const summary = (id: string, counts: Record<string, number>): BatchSummary => ({
  id,
  source: "upload",
  createdAt: "2026-12-20T10:00:00Z",
  updatedAt: "2026-12-20T10:00:00Z",
  total: Object.values(counts).reduce((a, b) => a + b, 0),
  counts,
});

const event = (
  batchId: string | null,
  fromStatus: string | null,
  toStatus: string,
  documentId = "d1",
): StatusEvent => ({ documentId, batchId, fromStatus, toStatus, at: "2026-12-20T10:01:00Z" });

describe("parseBatchList", () => {
  it("maps batches, keeps positive counts and works out the total from them", () => {
    const body = {
      items: [
        {
          id: "b1",
          source_channel: "upload",
          created_at: "2026-12-20T10:00:00Z",
          updated_at: "2026-12-20T10:05:00Z",
          total: 99,
          counts: { queued: 2, failed: 1, processed: 0, junk: "x" },
        },
        { source_channel: "upload" },
      ],
      total: 3,
    };
    expect(parseBatchList(body)).toEqual({
      items: [
        {
          id: "b1",
          source: "upload",
          createdAt: "2026-12-20T10:00:00Z",
          updatedAt: "2026-12-20T10:05:00Z",
          total: 3,
          counts: { queued: 2, failed: 1 },
        },
      ],
      total: 3,
    });
  });

  it("copes with a body that isn't a list", () => {
    expect(parseBatchList(null)).toEqual({ items: [], total: 0 });
  });
});

describe("parseBatchDetail", () => {
  const body = {
    id: "b1",
    source_channel: "upload",
    created_at: "2026-12-20T10:00:00Z",
    updated_at: "2026-12-20T10:00:00Z",
    counts: { failed: 1, not_a_bill: 1 },
    invoice_count: 2,
    documents: [
      {
        id: "d1",
        original_filename: "a.jpg",
        mime: "image/jpeg",
        sha256: "abcdef0123456789",
        page_count: 1,
        has_file: true,
        status: "failed",
        rejection_reason: null,
        failed_stage: "extract",
        created_at: "2026-12-20T10:00:00Z",
        corrected: true,
      },
      {
        id: "d2",
        original_filename: "b.jpg",
        mime: "image/jpeg",
        status: "not_a_bill",
        rejection_reason: "A photo of a cat",
        failed_stage: null,
      },
      { original_filename: "no id" },
    ],
  };

  it("maps the documents with the reason each one stopped", () => {
    const detail = parseBatchDetail(body);
    expect(detail?.invoiceCount).toBe(2);
    expect(detail?.total).toBe(2);
    expect(detail?.documents.map((d) => [d.id, d.status, d.reason])).toEqual([
      ["d1", "failed", "Failed while reading — retry, or replace the file"],
      ["d2", "not_a_bill", "A photo of a cat"],
    ]);
    expect(detail?.documents[0]).toMatchObject({ hasFile: true, version: "abcdef012345" });
    expect(detail?.documents.map((d) => d.corrected)).toEqual([true, false]);
  });

  it("says why a paused document waits, whatever reason it had before (S-33.2)", () => {
    const paused = {
      ...body,
      documents: [{ id: "d3", status: "paused", rejection_reason: "Screenshot: total unclear" }],
    };
    expect(parseBatchDetail(paused)?.documents.map((d) => d.reason)).toEqual([PAUSED_REASON]);
  });

  it("lists the skipped files, and none when the API sent none", () => {
    expect(parseBatchDetail(body)?.skipped).toEqual([]);
    const withSkipped = {
      ...body,
      skipped: [
        { filename: "bills.zip/notes.txt", reason: "Not a supported file type." },
        { filename: "bills.zip/x.bin" },
        { reason: "no name" },
      ],
    };
    expect(parseBatchDetail(withSkipped)?.skipped).toEqual([
      { filename: "bills.zip/notes.txt", reason: "Not a supported file type." },
      { filename: "bills.zip/x.bin", reason: "Not uploaded." },
    ]);
  });

  it("is null without an id", () => {
    expect(parseBatchDetail({ documents: [] })).toBeNull();
  });
});

describe("failedReason", () => {
  it("names the stage, or says something went wrong", () => {
    expect(failedReason("preprocess")).toBe("Failed while preparing — retry, or replace the file");
    expect(failedReason(null)).toBe(
      "Something went wrong while processing — retry, or replace the file",
    );
    expect(failedReason("unknown")).toContain("Something went wrong");
  });
});

describe("progress", () => {
  it("counts finished documents and tells whether the pipeline is still working", () => {
    const batch = summary("b1", { queued: 2, triage: 1, processed: 4, failed: 1, duplicate: 1 });
    expect(finishedCount(batch)).toBe(6);
    expect(isRunning(batch)).toBe(true);
    expect(isRunning(summary("b2", { processed: 3, unclear_image: 1 }))).toBe(false);
  });
});

describe("countChips", () => {
  it("puts what needs the user first, then work in progress, then done", () => {
    const chips = countChips({ processed: 4, queued: 2, failed: 1, needs_review: 1 });
    expect(chips.map((c) => [c.status, c.count, c.label])).toEqual([
      ["failed", 1, "Failed"],
      ["needs_review", 1, "Needs review"],
      ["queued", 2, "Queued"],
      ["processed", 4, "Done"],
    ]);
    expect(chips[0].tone).toBe("error");
  });
});

describe("groupByStatus", () => {
  const doc = (id: string, status: string): RecentDocument => ({
    id,
    filename: `${id}.jpg`,
    mime: "image/jpeg",
    status,
    pageCount: 1,
    hasFile: true,
    createdAt: "",
    reason: null,
    version: "",
  });

  it("groups in display order and keeps upload order inside a group", () => {
    const groups = groupByStatus([
      doc("a", "processed"),
      doc("b", "unclear_image"),
      doc("c", "processed"),
      doc("d", "failed"),
    ]);
    expect(groups.map((g) => [g.status, g.label, g.documents.map((d) => d.id)])).toEqual([
      ["failed", "Failed", ["d"]],
      ["unclear_image", "Unclear image", ["b"]],
      ["processed", "Done", ["a", "c"]],
    ]);
  });

  it("shows the first 20, what needs the user first, with each group's full count (S-35.8)", () => {
    const docs = [
      ...Array.from({ length: 22 }, (_, i) => doc(`p${i}`, "processed")),
      doc("u", "unclear_image"),
      doc("w", "password_needed"),
    ];
    const groups = shownGroups(docs, DOCUMENTS_SHOWN);
    expect(DOCUMENTS_SHOWN).toBe(20);
    expect(groups.flatMap((g) => g.documents).length).toBe(20);
    expect(groups.map((g) => [g.status, g.documents.length, g.total])).toEqual([
      ["password_needed", 1, 1],
      ["unclear_image", 1, 1],
      ["processed", 18, 22],
    ]);
    expect(shownGroups(docs, 40).flatMap((g) => g.documents).length).toBe(24);
    expect(shownGroups(docs, 1).map((g) => g.status)).toEqual(["password_needed"]);
  });
});

describe("applyEventToBatches", () => {
  const batches = [summary("b1", { queued: 2, preprocessing: 1 }), summary("b2", { processed: 1 })];

  it("moves one document from its old status to its new one", () => {
    const result = applyEventToBatches(batches, event("b1", "queued", "preprocessing"));
    expect(result.known).toBe(true);
    expect(result.batches[0]).toMatchObject({
      counts: { queued: 1, preprocessing: 2 },
      total: 3,
      updatedAt: "2026-12-20T10:01:00Z",
    });
    expect(result.batches[1]).toBe(batches[1]);
  });

  it("drops a status whose count reaches zero", () => {
    const result = applyEventToBatches(batches, event("b1", "preprocessing", "quality"));
    expect(result.batches[0].counts).toEqual({ queued: 2, quality: 1 });
  });

  it("adds a new document to the total", () => {
    const result = applyEventToBatches(batches, event("b2", null, "queued"));
    expect(result.batches[1]).toMatchObject({ counts: { processed: 1, queued: 1 }, total: 2 });
  });

  it("never counts below zero when the list is behind", () => {
    const result = applyEventToBatches(batches, event("b2", "failed", "queued"));
    expect(result.batches[1].counts).toEqual({ processed: 1, queued: 1 });
  });

  it("reports an unknown or missing batch, changing nothing", () => {
    for (const e of [event("b9", "queued", "preprocessing"), event(null, null, "queued")]) {
      const result = applyEventToBatches(batches, e);
      expect(result.known).toBe(false);
      expect(result.batches).toBe(batches);
    }
  });
});

describe("labels", () => {
  it("asks before deleting, naming the invoices that go too", () => {
    expect(deleteQuestion({ total: 10, invoiceCount: 3 })).toBe(
      "Delete this upload? This deletes 10 documents and 3 invoices. It can't be undone.",
    );
    expect(deleteQuestion({ total: 1, invoiceCount: 0 })).toBe(
      "Delete this upload? This deletes 1 document. It can't be undone.",
    );
    expect(deleteQuestion({ total: 2, invoiceCount: 1 })).toContain("2 documents and 1 invoice.");
  });

  it("labels the retry button and the source", () => {
    expect(retryLabel(1)).toBe("Retry failed");
    expect(retryLabel(3)).toBe("Retry 3 failed");
    expect(sourceLabel("upload")).toBe("Upload");
    expect(sourceLabel("other")).toBe("other");
  });
});

describe("time left", () => {
  const created = Date.parse("2026-12-20T10:00:00Z");
  const at = (seconds: number) => created + seconds * 1000;

  it("measures a new batch from its creation", () => {
    const batch = summary("b1", { processed: 10, queued: 40 });
    expect(progressStart(batch, at(100), false)).toEqual({ at: created, finished: 0 });
  });

  it("measures an old or restarted batch from now, with what was already finished", () => {
    const batch = summary("b1", { processed: 10, queued: 5 });
    expect(progressStart(batch, at(7200), false)).toEqual({ at: at(7200), finished: 10 });
    expect(progressStart(batch, at(100), true)).toEqual({ at: at(100), finished: 10 });
  });

  it("works out the time left at the pace so far", () => {
    const start = { at: created, finished: 0 };
    // 10 finished in 100s: 40 more take 400s.
    expect(
      secondsLeft(start, summary("b1", { processed: 8, failed: 2, triage: 40 }), at(100)),
    ).toBe(400);
  });

  it("gives no estimate before anything finished, too early, or when done", () => {
    const start = { at: created, finished: 0 };
    expect(secondsLeft(start, summary("b1", { queued: 50 }), at(100))).toBeNull();
    expect(secondsLeft(start, summary("b1", { processed: 1, queued: 49 }), at(2))).toBeNull();
    expect(secondsLeft(start, summary("b1", { processed: 50 }), at(100))).toBeNull();
  });

  it("labels the time left", () => {
    expect(timeLeftLabel(null)).toBeNull();
    expect(timeLeftLabel(30)).toBe("Less than a minute left");
    expect(timeLeftLabel(250)).toBe("About 4 min left");
    expect(timeLeftLabel(3600)).toBe("About 1 h left");
    expect(timeLeftLabel(4800)).toBe("About 1 h 20 min left");
  });
});

describe("documentNote", () => {
  const row = (status: string, docKind: string | null): RecentDocument => ({
    id: "c1",
    filename: "contract.pdf",
    mime: "application/pdf",
    status,
    pageCount: 2,
    hasFile: true,
    createdAt: "",
    reason: null,
    version: "",
    mergedInto: null,
    docKind,
  });

  it("marks a finished contract as not spending (S-21.4)", () => {
    expect(documentNote(row("processed", "contract"), [])).toBe(
      "Contract · not counted as spending",
    );
    expect(documentNote(row("extracting", "contract"), [])).toBeNull();
    expect(documentNote(row("processed", "tax_invoice"), [])).toBeNull();
  });

  it("marks a finished travel record as flights, not spending (S-34.20)", () => {
    expect(documentNote(row("processed", "travel_record"), [])).toBe(
      "Travel record · flights added to Travel",
    );
    expect(documentNote(row("extracting", "travel_record"), [])).toBeNull();
  });

  it("reads the kind from the batch", () => {
    const detail = parseBatchDetail({
      id: "b1",
      documents: [{ id: "c1", status: "processed", doc_kind: "contract" }],
    });
    expect(detail?.documents[0].docKind).toBe("contract");
  });

  it("says what a split document became, and which part each part is (S-34.11)", () => {
    const detail = parseBatchDetail({
      id: "b1",
      documents: [
        { id: "o", status: "split", original_filename: "order.pdf", page_count: 4 },
        { id: "p2", status: "processed", split_from: "o", split_first_page: 2, split_last_page: 3 },
        { id: "p1", status: "processed", split_from: "o", split_first_page: 1, split_last_page: 1 },
        {
          id: "p4",
          status: "needs_review",
          split_from: "o",
          split_first_page: 4,
          split_last_page: 4,
        },
      ],
    });
    const docs = detail?.documents ?? [];
    expect(docs.map((d) => documentNote(d, docs))).toEqual([
      "Split into 3 invoices",
      "Part 2 of 3 · pages 2-3",
      "Part 1 of 3 · page 1",
      "Part 3 of 3 · page 4",
    ]);
    expect(changesSplits({ toStatus: "split" })).toBe(true);
    expect(changesSplits({ toStatus: "processed" })).toBe(false);
  });
});

describe("merging", () => {
  const doc = (id: string, status: string, mergedInto: string | null = null): RecentDocument => ({
    id,
    filename: `${id}.jpg`,
    mime: "image/jpeg",
    status,
    pageCount: 1,
    hasFile: true,
    createdAt: "",
    reason: null,
    version: "",
    mergedInto,
  });
  const documents = [doc("p1", "processed"), doc("p2", "merged", "p1"), doc("p3", "processed")];

  it("parses suggestions and merged_into, dropping rows that don't fit", () => {
    const detail = parseBatchDetail({
      id: "b1",
      documents: [
        { id: "p1", status: "processed" },
        { id: "p2", status: "merged", merged_into: "p1" },
      ],
      suggestions: [
        { id: "s1", first_id: "p1", second_id: "p2", signal: "weak" },
        { id: "s2", first_id: "p1" },
      ],
    });
    expect(detail?.suggestions).toEqual([{ id: "s1", firstId: "p1", secondId: "p2" }]);
    expect(detail?.documents.map((d) => d.mergedInto)).toEqual([null, "p1"]);
    expect(parseBatchDetail({ id: "b1" })?.suggestions).toEqual([]);
  });

  it("names the document a merged one went into", () => {
    expect(mergedNote(documents[1], documents)).toBe("Merged into p1.jpg");
    expect(mergedNote(doc("x", "merged", "gone"), documents)).toBe("Merged into another document");
    expect(mergedNote(documents[0], documents)).toBeNull();
  });

  it("knows which documents can be split", () => {
    expect([...mergeTargets(documents)]).toEqual(["p1"]);
  });

  it("asks about a suggestion by its file names", () => {
    expect(suggestionQuestion({ id: "s", firstId: "p1", secondId: "p3" }, documents)).toBe(
      "Merge p1.jpg and p3.jpg? They may be one invoice.",
    );
    expect(suggestionQuestion({ id: "s", firstId: "p1", secondId: "nope" }, documents)).toBeNull();
  });

  it("reloads the batch when a document is merged or split", () => {
    expect(changesMerges(event("b1", "processed", "merged"))).toBe(true);
    expect(changesMerges(event("b1", "merged", "triage"))).toBe(true);
    expect(changesMerges(event("b1", "triage", "extracting"))).toBe(false);
  });

  it("shows merged documents last, as finished", () => {
    expect(finishedCount({ counts: { merged: 1, processed: 1 } })).toBe(2);
    expect(countChips({ merged: 1, processed: 1 }).map((c) => [c.status, c.label])).toEqual([
      ["processed", "Done"],
      ["merged", "Merged"],
    ]);
  });
});
