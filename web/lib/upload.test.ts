import { describe, expect, it } from "vitest";

import {
  MAX_FILE_BYTES,
  MAX_FILES_PER_REQUEST,
  MAX_REQUEST_BYTES,
  TOO_BIG_TOGETHER,
  TOO_MANY,
  TOO_LARGE,
  formatSize,
  canReplace,
  hasReason,
  parseDocumentList,
  parseUploadResponse,
  archiveSummary,
  isZipName,
  MAX_ZIP_BYTES,
  precheckUpload,
  UPLOAD_ACCEPT_ATTR,
  ACCEPT_ATTR,
  ACCEPTED_TYPES,
  ZIP_TOO_LARGE,
  precheck,
  precheckCombined,
  readUploadReply,
  parseRetryAfter,
  retryDelaySeconds,
  retryOnTooMany,
  DEFAULT_RETRY_SECONDS,
  MAX_RETRY_SECONDS,
  REREAD_QUESTION,
  rereadQuestion,
  resultLabel,
  runPool,
  sizeLabel,
  uploadIntoOneBatch,
  type UploadAttempt,
  shownReason,
  statusChip,
  thumbnailUrl,
  versioned,
  type RecentDocument,
} from "./upload";

describe("parseUploadResponse", () => {
  it("maps results and drops rows that don't fit", () => {
    const body = {
      batch_id: "b1",
      results: [
        {
          filename: "a.jpg",
          status: "stored",
          document_id: "d1",
          duplicate_of: null,
          reason: null,
        },
        { filename: "b.jpg", status: "duplicate", document_id: "d2", duplicate_of: "d0" },
        { filename: "c.docx", status: "rejected", document_id: null, reason: "Not supported." },
        { filename: "d.jpg", status: "weird" },
        null,
      ],
    };
    expect(parseUploadResponse(body)).toEqual({
      batchId: "b1",
      results: [
        {
          filename: "a.jpg",
          status: "stored",
          documentId: "d1",
          duplicateOf: null,
          reason: null,
          archive: null,
        },
        {
          filename: "b.jpg",
          status: "duplicate",
          documentId: "d2",
          duplicateOf: "d0",
          reason: null,
          archive: null,
        },
        {
          filename: "c.docx",
          status: "rejected",
          documentId: null,
          duplicateOf: null,
          reason: "Not supported.",
          archive: null,
        },
      ],
    });
  });

  it("is null without results", () => {
    expect(parseUploadResponse({ detail: "x" })).toBeNull();
    expect(parseUploadResponse(null)).toBeNull();
  });
});

describe("readUploadReply", () => {
  const rejected = {
    batch_id: null,
    results: [{ filename: "a.docx", status: "rejected", reason: "Not a supported file type." }],
  };

  it("treats a 422 with results as a result", () => {
    const reply = readUploadReply(422, rejected);
    expect(reply.ok).toBe(true);
    if (reply.ok) expect(reply.data.results[0].status).toBe("rejected");
  });

  it("shows the detail of a refused request", () => {
    expect(readUploadReply(422, { detail: "Upload at most 50 files at a time." })).toEqual({
      ok: false,
      status: 422,
      message: "Upload at most 50 files at a time.",
    });
  });

  it("keeps server internals off the screen", () => {
    const reply = readUploadReply(500, { detail: "Traceback ..." });
    expect(reply.ok).toBe(false);
    if (!reply.ok) expect(reply.message).not.toContain("Traceback");
    expect(readUploadReply(413, null)).toEqual({ ok: false, status: 413, message: TOO_LARGE });
  });

  it("passes on the batch-not-found message", () => {
    expect(readUploadReply(404, { detail: "Batch not found." })).toEqual({
      ok: false,
      status: 404,
      message: "Batch not found.",
    });
  });
});

describe("resultLabel and precheck", () => {
  it("labels each outcome", () => {
    expect(resultLabel({ status: "stored", reason: null })).toBe("Uploaded");
    expect(resultLabel({ status: "duplicate", reason: null })).toBe("Already uploaded");
    expect(resultLabel({ status: "rejected", reason: "Too big." })).toBe("Too big.");
    expect(resultLabel({ status: "rejected", reason: null })).toBe("Not uploaded.");
  });

  it("refuses files over the limit before sending", () => {
    expect(precheck({ size: MAX_FILE_BYTES })).toBeNull();
    expect(precheck({ size: MAX_FILE_BYTES + 1 })).toBe(TOO_LARGE);
  });
});

describe("precheckCombined", () => {
  it("keeps a combined upload within the pass-through limit", () => {
    expect(precheckCombined([{ size: 10 }, { size: 20 }])).toBeNull();
    expect(precheckCombined([{ size: MAX_REQUEST_BYTES }, { size: 1 }])).toBe(TOO_BIG_TOGETHER);
    expect(
      precheckCombined(Array.from({ length: MAX_FILES_PER_REQUEST + 1 }, () => ({ size: 1 }))),
    ).toBe(TOO_MANY);
  });
});

describe("runPool", () => {
  it("runs every item with at most `limit` at once", async () => {
    let running = 0;
    let peak = 0;
    const done: number[] = [];
    await runPool([1, 2, 3, 4, 5, 6, 7], 3, async (n) => {
      running++;
      peak = Math.max(peak, running);
      await new Promise((r) => setTimeout(r, 5));
      done.push(n);
      running--;
    });
    expect(done.sort()).toEqual([1, 2, 3, 4, 5, 6, 7]);
    expect(peak).toBe(3);
  });

  it("does nothing for no items", async () => {
    await runPool([], 3, () => Promise.reject(new Error("not called")));
  });
});

describe("documents list", () => {
  const doc = (over: Partial<RecentDocument> = {}): RecentDocument => ({
    id: "d1",
    filename: "a.jpg",
    mime: "image/jpeg",
    status: "queued",
    pageCount: 1,
    hasFile: true,
    createdAt: "2026-12-17T10:00:00Z",
    reason: null,
    version: "",
    ...over,
  });

  it("parses items", () => {
    const body = {
      items: [
        {
          id: "d1",
          original_filename: "a.jpg",
          mime: "image/jpeg",
          status: "queued",
          page_count: 1,
          has_file: true,
          created_at: "2026-12-17T10:00:00Z",
        },
        { original_filename: "no id" },
      ],
    };
    expect(parseDocumentList(body)).toEqual([doc({ sourceEmail: null, gmailAccount: null })]);
    expect(parseDocumentList({})).toEqual([]);
  });

  it("keeps the rejection reason", () => {
    const reason = "Too blurry — hold steady and retake";
    const body = { items: [{ id: "d1", status: "unclear_image", rejection_reason: reason }] };
    expect(parseDocumentList(body)[0].reason).toBe(reason);
  });

  it("shows a reason only while the document is stopped with one", () => {
    const reason = "Too dark — add light and retake";
    expect(shownReason(doc({ status: "unclear_image", reason }))).toBe(reason);
    expect(shownReason(doc({ status: "failed", reason }))).toBe(reason);
    expect(shownReason(doc({ status: "queued", reason }))).toBeNull(); // retried
    expect(hasReason("unclear_image")).toBe(true);
    expect(hasReason("not_a_bill")).toBe(true);
    expect(hasReason("triage")).toBe(false);
  });

  it("shows the model's reason for not a bill, and the note for several receipts", () => {
    const reason = "Restaurant menu, no purchase";
    expect(shownReason(doc({ status: "not_a_bill", reason }))).toBe(reason);
    const several = "Several receipts here. Mark each one to read it on its own";
    expect(shownReason(doc({ status: "needs_review", reason: several }))).toBe(several);
  });

  it("falls back to a friendly message when no reason was stored", () => {
    expect(shownReason(doc({ status: "failed" }))).toBe(
      "Something went wrong while processing — try again or replace the file",
    );
    expect(shownReason(doc({ status: "not_a_bill" }))).toBe("This doesn't look like a bill");
    expect(shownReason(doc({ status: "unclear_image" }))).toMatch(/^The photo isn't clear/);
    expect(shownReason(doc({ status: "needs_review" }))).toBeNull();
  });

  it("offers replace only for documents the user can fix", () => {
    for (const status of ["unclear_image", "not_a_bill", "failed", "password_needed"])
      expect(canReplace(status)).toBe(true);
    for (const status of ["queued", "triage", "processed", "needs_review", "duplicate"])
      expect(canReplace(status)).toBe(false);
  });

  it("versions file URLs by the file's hash, so a replaced file isn't served from cache", () => {
    const body = { items: [{ id: "d1", sha256: "ab".repeat(32) }] };
    expect(parseDocumentList(body)[0].version).toBe("abababababab");
    expect(thumbnailUrl(doc({ version: "abababababab" }))).toBe(
      "/api/documents/d1/file?v=abababababab",
    );
    expect(versioned("/x", "")).toBe("/x");
  });

  it("picks a thumbnail only for images a browser can show", () => {
    expect(thumbnailUrl(doc())).toBe("/api/documents/d1/file");
    expect(thumbnailUrl(doc({ hasFile: false, pageCount: 2 }))).toBe("/api/documents/d1/pages/1");
    expect(thumbnailUrl(doc({ mime: "application/pdf", pageCount: 0 }))).toBeNull();
    expect(thumbnailUrl(doc({ mime: "image/heic" }))).toBeNull();
    expect(thumbnailUrl(doc({ mime: "multipart/mixed", hasFile: false }))).toBeNull();
  });

  it("uses the processed first page once a document is preprocessed", () => {
    const heic = { mime: "image/heic", pageCount: 1 };
    expect(thumbnailUrl(doc({ ...heic, status: "processed" }))).toBe("/api/documents/d1/pages/1");
    expect(thumbnailUrl(doc({ ...heic, status: "preprocessing" }))).toBeNull();
    expect(thumbnailUrl(doc({ ...heic, status: "failed" }))).toBeNull();
    expect(thumbnailUrl(doc({ status: "triage" }))).toBe("/api/documents/d1/pages/1");
  });

  it("labels statuses", () => {
    expect(statusChip("queued")).toEqual({ label: "Queued", tone: "neutral" });
    expect(statusChip("duplicate").label).toBe("Already uploaded");
    expect(statusChip("split")).toEqual({ label: "Split", tone: "neutral" });
    expect(statusChip("triage")).toEqual({ label: "Classifying", tone: "info" });
    expect(statusChip("new_status")).toEqual({ label: "new_status", tone: "neutral" });
  });

  it("formats sizes", () => {
    expect(formatSize(500)).toBe("500 B");
    expect(formatSize(312 * 1024)).toBe("312 KB");
    expect(formatSize(4.2 * 1024 * 1024)).toBe("4.2 MB");
  });
});

describe("sizeLabel", () => {
  it("shows the size of a file sent as it is", () => {
    expect(sizeLabel({ size: 2048 })).toBe("2 KB");
    expect(sizeLabel({ size: 2048, originalSize: 2048 })).toBe("2 KB");
  });
  it("shows before and after for a compressed photo", () => {
    expect(sizeLabel({ size: 480 * 1024, originalSize: 4.1 * 1024 * 1024 })).toBe(
      "4.1 MB → 480 KB",
    );
  });
});

describe("uploadIntoOneBatch", () => {
  const stored = (batchId: string): UploadAttempt => ({ ok: true, data: { batchId, results: [] } });
  const failed: UploadAttempt = { ok: false, status: 0, message: "x" };

  it("sends the rest into the batch the first stored file made", async () => {
    const calls: [string, string | null][] = [];
    await uploadIntoOneBatch(["a", "b", "c"], async (item, batchId) => {
      calls.push([item, batchId]);
      return stored("B1");
    });
    expect(calls[0]).toEqual(["a", null]);
    expect(calls.slice(1).map(([, b]) => b)).toEqual(["B1", "B1"]);
  });

  it("keeps trying one at a time until a file is stored", async () => {
    const calls: [string, string | null][] = [];
    await uploadIntoOneBatch(["a", "b", "c"], async (item, batchId) => {
      calls.push([item, batchId]);
      return item === "a" ? failed : stored("B2");
    });
    expect(calls).toEqual([
      ["a", null],
      ["b", null],
      ["c", "B2"],
    ]);
  });
});

describe("ZIP uploads (S-17.1)", () => {
  it("reads the archive a file came out of", () => {
    const parsed = parseUploadResponse({
      batch_id: "b1",
      results: [
        { filename: "2023/a.jpg", status: "stored", document_id: "d1", archive: "bills.zip" },
        { filename: "x.jpg", status: "stored", document_id: "d2" },
      ],
    });
    expect(parsed?.results.map((r) => r.archive)).toEqual(["bills.zip", null]);
  });

  it("allows a ZIP up to the request limit, other files up to 25 MB", () => {
    expect(precheckUpload({ name: "bills.ZIP", size: MAX_FILE_BYTES + 1 })).toBeNull();
    expect(precheckUpload({ name: "bills.zip", size: MAX_ZIP_BYTES + 1 })).toBe(ZIP_TOO_LARGE);
    expect(precheckUpload({ name: "a.pdf", size: MAX_FILE_BYTES + 1 })).toBe(TOO_LARGE);
    expect(isZipName("a.zip.pdf")).toBe(false);
  });

  it("sums up a ZIP's files", () => {
    const r = (status: "stored" | "duplicate" | "rejected") => ({ status });
    expect(archiveSummary([r("stored"), r("stored"), r("rejected")])).toBe(
      "2 uploaded · 1 skipped",
    );
    expect(archiveSummary([r("duplicate"), r("rejected"), r("rejected")])).toBe(
      "1 already uploaded · 2 skipped",
    );
  });

  it("lets a ZIP through the Upload tab's picker", () => {
    expect(UPLOAD_ACCEPT_ATTR).toContain(".zip");
  });

  it("lets text files through the picker (S-34.32)", () => {
    expect(ACCEPT_ATTR.split(",")).toContain(".txt");
    expect(ACCEPTED_TYPES).toContain("TXT");
  });

  it("lets CSV and Excel statements through the Upload tab's picker (S-25.4)", () => {
    expect(UPLOAD_ACCEPT_ATTR).toContain(".csv");
    expect(UPLOAD_ACCEPT_ATTR).toContain(".xlsx");
  });
});

describe("rereadQuestion", () => {
  const docs = [{ id: "a", corrected: true }, { id: "b", corrected: false }, { id: "c" }];

  it("asks before a corrected document is read again (S-36.6)", () => {
    expect(rereadQuestion(docs, ["b", "a"])).toBe(REREAD_QUESTION);
    expect(REREAD_QUESTION).toContain("corrections");
  });

  it("asks nothing when none of them was corrected", () => {
    expect(rereadQuestion(docs, ["b", "c"])).toBeNull();
    expect(rereadQuestion(docs, [])).toBeNull();
  });
});

describe("uploads retry on 429 (S-36.10)", () => {
  const tooMany = (retryAfter?: number): UploadAttempt => ({
    ok: false,
    status: 429,
    message: "Too many requests.",
    retryAfter,
  });
  const stored: UploadAttempt = { ok: true, data: { batchId: "b1", results: [] } };

  it("reads Retry-After as seconds or as a date", () => {
    expect(parseRetryAfter("17")).toBe(17);
    expect(parseRetryAfter(" 3 ")).toBe(3);
    const now = Date.parse("2027-01-02T10:00:00Z");
    expect(parseRetryAfter("Sat, 02 Jan 2027 10:00:30 GMT", now)).toBe(30);
    expect(parseRetryAfter("Sat, 02 Jan 2027 09:59:00 GMT", now)).toBe(0);
    expect(parseRetryAfter(null)).toBeUndefined();
    expect(parseRetryAfter("soon")).toBeUndefined();
  });

  it("keeps the server's wait within bounds", () => {
    expect(retryDelaySeconds(undefined)).toBe(DEFAULT_RETRY_SECONDS);
    expect(retryDelaySeconds(0)).toBe(1);
    expect(retryDelaySeconds(12)).toBe(12);
    expect(retryDelaySeconds(3600)).toBe(MAX_RETRY_SECONDS);
  });

  it("a 429 reply carries the wait the server gave", () => {
    expect(readUploadReply(429, { detail: "Too many requests." }, "42")).toMatchObject({
      ok: false,
      status: 429,
      retryAfter: 42,
    });
  });

  it("sends again after the time the server gives, then succeeds", async () => {
    const replies = [tooMany(7), tooMany(), stored];
    const waits: number[] = [];
    const result = await retryOnTooMany(async () => replies.shift()!, {
      sleep: async (ms) => void waits.push(ms),
    });
    expect(result).toBe(stored);
    expect(waits).toEqual([7000, DEFAULT_RETRY_SECONDS * 1000]);
  });

  it("gives up after the last try and returns the 429", async () => {
    let calls = 0;
    const result = await retryOnTooMany(
      async () => {
        calls++;
        return tooMany(1);
      },
      { sleep: async () => {}, tries: 3 },
    );
    expect(calls).toBe(3);
    expect(result).toMatchObject({ ok: false, status: 429 });
  });

  it("doesn't retry other failures", async () => {
    let calls = 0;
    const failed: UploadAttempt = { ok: false, status: 500, message: "x" };
    await retryOnTooMany(
      async () => {
        calls++;
        return failed;
      },
      { sleep: async () => {} },
    );
    expect(calls).toBe(1);
  });
});
