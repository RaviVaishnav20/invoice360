import { describe, expect, it } from "vitest";

import {
  INITIAL_VIEW,
  MAX_ZOOM,
  MIN_ZOOM,
  clampPage,
  clampZoom,
  fileUrl,
  fixesFor,
  pagesLabel,
  retryPagesUrl,
  skipPagesUrl,
  unreadPagesActions,
  openUrl,
  pageUrl,
  parseDocumentDetail,
  contractHref,
  canReadAgain,
  keepKindUrl,
  readFixReply,
  rotateRight,
  viewSource,
  viewTransform,
  zoomIn,
  zoomLabel,
  zoomOut,
  parseStatementParts,
  partLabel,
  pdfAssetOptions,
  type ViewerDocument,
} from "@/lib/viewer";

const doc = (over: Partial<ViewerDocument> = {}): ViewerDocument => ({
  id: "d1",
  filename: "bill.pdf",
  mime: "application/pdf",
  status: "queued",
  hasFile: true,
  pages: [],
  reason: null,
  failedPages: [],
  version: "",
  contractId: null,
  statementId: null,
  statements: [],
  password: null,
  splitFrom: null,
  splitParts: [],
  splitFromFilename: null,
  markReceiptsOn: null,
  userKind: null,
  looksLike: null,
  unreadPages: [],
  corrected: false,
  sourceEmail: null,
  gmailAccount: null,
  ...over,
});

describe("parseDocumentDetail", () => {
  it("reads the detail and sorts its pages", () => {
    const parsed = parseDocumentDetail({
      id: "d1",
      original_filename: "a.jpg",
      mime: "image/jpeg",
      status: "processed",
      has_file: false,
      pages: [
        { page_no: 2, mime: "image/png" },
        { page_no: 1, mime: "image/jpeg" },
        { page_no: 0, mime: "image/jpeg" },
        { mime: "image/jpeg" },
      ],
    });
    expect(parsed).toEqual({
      id: "d1",
      filename: "a.jpg",
      mime: "image/jpeg",
      status: "processed",
      hasFile: false,
      pages: [
        { pageNo: 1, mime: "image/jpeg" },
        { pageNo: 2, mime: "image/png" },
      ],
      reason: null,
      failedPages: [],
      version: "",
      contractId: null,
      statementId: null,
      statements: [],
      password: null,
      splitFrom: null,
      splitParts: [],
      splitFromFilename: null,
      markReceiptsOn: null,
      userKind: null,
      looksLike: null,
      unreadPages: [],
      corrected: false,
      sourceEmail: null,
      gmailAccount: null,
    });
  });

  it("reads the parts of a split and the original a part was cut from (S-34.11)", () => {
    const parsed = parseDocumentDetail({
      id: "p2",
      split_from: "orig",
      split_first_page: 2,
      split_last_page: 2,
      split_from_filename: "order.pdf",
      split_parts: [
        { id: "p2", split_first_page: 2, split_last_page: 2, status: "processed" },
        { id: "p1", split_first_page: 1, split_last_page: 1, status: "processed" },
        { id: "bad", split_first_page: 0, split_last_page: 1 },
      ],
    });
    expect(parsed?.splitFrom).toBe("orig");
    expect(parsed?.splitFromFilename).toBe("order.pdf");
    expect(parsed?.splitParts).toEqual([
      { id: "p1", firstPage: 1, lastPage: 1, box: null },
      { id: "p2", firstPage: 2, lastPage: 2, box: null },
    ]);
  });

  it("reads the contract read from a contract document (S-21.4)", () => {
    expect(parseDocumentDetail({ id: "d1", contract_id: "c1" })?.contractId).toBe("c1");
  });

  it("reads the statement read from a statement document (S-25.3)", () => {
    expect(parseDocumentDetail({ id: "d1", statement_id: "s1" })?.statementId).toBe("s1");
  });

  it("reads the statements joined in one PDF, and names each by its month (S-34.7)", () => {
    const parts = parseDocumentDetail({
      id: "d1",
      statement_id: "s1",
      statements: [
        { id: "s1", part_no: 1, period_start: "2025-01-01", period_end: "2025-01-31" },
        {
          id: "s2",
          part_no: 2,
          period_start: "2025-02-01",
          period_end: null,
          check_status: "failed",
        },
        { id: "s3", part_no: 3 },
        { part_no: 4 },
      ],
    })?.statements;
    expect(parts?.map((p) => [p.id, p.partNo, p.checkStatus])).toEqual([
      ["s1", 1, null],
      ["s2", 2, "failed"],
      ["s3", 3, null],
    ]);
    expect(parts?.map(partLabel)).toEqual(["Jan 2025", "Feb 2025", "Statement 3"]);
    expect(parseStatementParts("x")).toEqual([]);
  });

  it("reads the reason, the failed pages and the file's version", () => {
    const parsed = parseDocumentDetail({
      id: "d1",
      status: "unclear_image",
      rejection_reason: "Too blurry — hold steady and retake (page 2)",
      failed_pages: [2, "x", 0],
      sha256: "0123456789abcdef",
    });
    expect(parsed?.reason).toBe("Too blurry — hold steady and retake (page 2)");
    expect(parsed?.failedPages).toEqual([2]);
    expect(parsed?.version).toBe("0123456789ab");
  });

  it("returns null without an id", () => {
    expect(parseDocumentDetail({ detail: "Document not found." })).toBeNull();
    expect(parseDocumentDetail(null)).toBeNull();
  });
});

describe("viewSource", () => {
  it("shows a spreadsheet statement as a table, with no pages (S-25.4)", () => {
    expect(viewSource(doc({ mime: "text/csv" }))).toEqual({ kind: "table" });
    const xlsx = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
    expect(viewSource(doc({ mime: xlsx }))).toEqual({ kind: "table" });
  });

  it("shows a text file as its drawn pages (S-34.32)", () => {
    const pages = [{ pageNo: 1, mime: "image/png" }];
    expect(viewSource(doc({ mime: "text/plain", pages })).kind).toBe("images");
  });

  it("reads a PDF from its file", () => {
    expect(viewSource(doc())).toEqual({
      kind: "pdf",
      url: "/api/documents/d1/file",
      pageUrls: [],
    });
  });

  it("keeps a PDF's rendered pages, to show when the PDF itself can't be opened", () => {
    const rendered = doc({
      pages: [
        { pageNo: 2, mime: "image/jpeg" },
        { pageNo: 1, mime: "image/png" },
      ],
    });
    expect(viewSource(rendered)).toEqual({
      kind: "pdf",
      url: "/api/documents/d1/file",
      pageUrls: ["/api/documents/d1/pages/2", "/api/documents/d1/pages/1"],
    });
    const unrendered = doc({ pages: [{ pageNo: 1, mime: "application/pdf" }] });
    expect(viewSource(unrendered)).toMatchObject({ pageUrls: [] });
  });

  it("shows an image document's file until its pages are viewable", () => {
    const image = doc({ mime: "image/heic", pages: [{ pageNo: 1, mime: "image/heic" }] });
    expect(viewSource(image)).toEqual({ kind: "images", urls: ["/api/documents/d1/file"] });
  });

  it("shows a preprocessed HEIC as its JPEG page, not the HEIC file", () => {
    const image = doc({ mime: "image/heic", pages: [{ pageNo: 1, mime: "image/jpeg" }] });
    expect(viewSource(image)).toEqual({ kind: "images", urls: ["/api/documents/d1/pages/1"] });
  });

  it("shows a combined document page by page", () => {
    const combined = doc({
      mime: "image/jpeg",
      hasFile: false,
      pages: [
        { pageNo: 1, mime: "image/jpeg" },
        { pageNo: 2, mime: "image/png" },
      ],
    });
    expect(viewSource(combined)).toEqual({
      kind: "images",
      urls: ["/api/documents/d1/pages/1", "/api/documents/d1/pages/2"],
    });
  });

  it("has nothing to show without a file or image pages", () => {
    expect(viewSource(doc({ hasFile: false }))).toEqual({ kind: "none" });
    expect(viewSource(doc({ mime: "text/plain" }))).toEqual({ kind: "none" });
  });

  it("adds the file's version to every URL, so a replaced file isn't shown from cache", () => {
    expect(viewSource(doc({ version: "v1" }))).toEqual({
      kind: "pdf",
      url: "/api/documents/d1/file?v=v1",
      pageUrls: [],
    });
    const pages = doc({
      mime: "image/jpeg",
      version: "v1",
      pages: [{ pageNo: 1, mime: "image/jpeg" }],
    });
    expect(viewSource(pages)).toEqual({ kind: "images", urls: ["/api/documents/d1/pages/1?v=v1"] });
    expect(openUrl(doc({ version: "v1" }))).toBe("/api/documents/d1/file?v=v1");
  });

  it("escapes the id in URLs", () => {
    expect(fileUrl("a/b")).toBe("/api/documents/a%2Fb/file");
    expect(pageUrl("a/b", 3)).toBe("/api/documents/a%2Fb/pages/3");
  });

  it("offers the file to open only when there is one", () => {
    expect(openUrl(doc())).toBe("/api/documents/d1/file");
    expect(openUrl(doc({ hasFile: false }))).toBeNull();
  });
});

describe("page, zoom and rotation", () => {
  it("keeps the page in range", () => {
    expect(clampPage(0, 3)).toBe(1);
    expect(clampPage(4, 3)).toBe(3);
    expect(clampPage(2, 3)).toBe(2);
    expect(clampPage(2, 0)).toBe(1);
  });

  it("zooms in steps within limits", () => {
    expect(zoomIn(1)).toBe(1.25);
    expect(zoomOut(1)).toBe(0.8);
    expect(zoomIn(MAX_ZOOM)).toBe(MAX_ZOOM);
    expect(zoomOut(MIN_ZOOM)).toBe(MIN_ZOOM);
    expect(clampZoom(100)).toBe(MAX_ZOOM);
    expect(zoomLabel(1.25)).toBe("125%");
  });

  it("rotates a quarter turn at a time, back to 0", () => {
    expect(rotateRight(0)).toBe(90);
    expect(rotateRight(270)).toBe(0);
  });

  it("builds the transform", () => {
    expect(viewTransform(INITIAL_VIEW)).toBe("translate(0px, 0px) scale(1) rotate(0deg)");
    expect(viewTransform({ zoom: 2, rotation: 90, x: 10, y: -5 })).toBe(
      "translate(10px, -5px) scale(2) rotate(90deg)",
    );
  });
});

describe("contractHref", () => {
  it("links to a processed document's contract only", () => {
    expect(contractHref(doc({ status: "processed", contractId: "c 1" }))).toBe("/contracts/c%201");
    expect(contractHref(doc({ status: "extracting", contractId: "c1" }))).toBeNull();
    expect(contractHref(doc({ status: "processed" }))).toBeNull();
  });
});

describe("what the user said it is (S-34.21)", () => {
  it("reads the kind and what a mismatch looks like", () => {
    const parsed = parseDocumentDetail({
      id: "d1",
      status: "needs_review",
      user_kind: "invoice",
      looks_like: "statement",
    });
    expect(parsed?.userKind).toBe("invoice");
    expect(parsed?.looksLike).toBe("statement");
    expect(parseDocumentDetail({ id: "d1", user_kind: null })?.userKind).toBeNull();
  });

  it("offers to keep the user's kind only for a mismatch in review", () => {
    const mismatch = doc({ status: "needs_review", userKind: "invoice", looksLike: "statement" });
    expect(fixesFor(mismatch).mismatch).toEqual({ said: "invoice", looksLike: "statement" });
    expect(fixesFor(doc({ status: "needs_review", userKind: "invoice" })).mismatch).toBeNull();
    expect(keepKindUrl("d 1")).toBe("/documents/d%201/keep-kind");
  });

  it("offers 'Read again as' for finished or stopped documents only", () => {
    for (const status of ["processed", "needs_review", "not_a_bill", "unclear_image", "failed"])
      expect(canReadAgain(doc({ status }))).toBe(true);
    for (const status of ["queued", "triage", "extracting", "split", "merged", "password_needed"])
      expect(canReadAgain(doc({ status }))).toBe(false);
  });
});

describe("the password prompt (S-24.3)", () => {
  const prompt = {
    bank: "Emirates NBD",
    account_id: "a1",
    hint: "Card member DOB",
    ask_every_time: false,
    attempts_left: 4,
  };

  it("is read only while the document needs a password", () => {
    expect(
      parseDocumentDetail({ id: "d1", status: "password_needed", password: prompt })?.password,
    ).toEqual({
      bank: "Emirates NBD",
      accountId: "a1",
      hint: "Card member DOB",
      askEveryTime: false,
      attemptsLeft: 4,
    });
    expect(parseDocumentDetail({ id: "d1", status: "queued", password: prompt })?.password).toBe(
      null,
    );
  });

  it("is offered with Replace file until the tries run out", () => {
    const password = {
      bank: null,
      accountId: null,
      hint: null,
      askEveryTime: false,
      attemptsLeft: 1,
    };
    const fixes = fixesFor(doc({ status: "password_needed", password }));
    expect(fixes.password).toEqual(password);
    expect(fixes.replace).toBe(true);
    const spent = fixesFor(
      doc({ status: "password_needed", password: { ...password, attemptsLeft: 0 } }),
    );
    expect(spent.password).toBeNull();
    expect(spent.replace).toBe(true);
  });
});

describe("fixesFor", () => {
  const photos = [
    { pageNo: 1, mime: "image/jpeg" },
    { pageNo: 2, mime: "image/jpeg" },
  ];

  it("offers nothing for a document on its way or done", () => {
    expect(fixesFor(doc({ status: "triage" }))).toEqual({
      reason: null,
      replace: false,
      tryAgain: false,
      processAnyway: false,
      mismatch: null,
      retakePages: [],
      password: null,
      unreadPages: [],
    });
    expect(fixesFor(doc({ status: "processed" })).replace).toBe(false);
  });

  it("offers replace for an unclear photo, with its reason", () => {
    const reason = "Too blurry — hold steady and retake";
    const fixes = fixesFor(doc({ status: "unclear_image", reason, mime: "image/jpeg" }));
    expect(fixes).toEqual({
      reason,
      replace: true,
      tryAgain: true,
      processAnyway: false,
      mismatch: null,
      retakePages: [],
      password: null,
      unreadPages: [],
    });
  });

  it("offers 'Retake page N' for the failed pages of a combined document", () => {
    const combined = doc({ status: "unclear_image", hasFile: false, pages: photos });
    expect(fixesFor({ ...combined, failedPages: [2] }).retakePages).toEqual([2]);
    // A single file that was cut into tiles is replaced whole.
    const tiles = doc({ status: "unclear_image", hasFile: true, pages: photos, failedPages: [2] });
    expect(fixesFor(tiles).retakePages).toEqual([]);
  });

  it("offers 'process anyway' and replace for not a bill", () => {
    const reason = "Photo of a person";
    const fixes = fixesFor(doc({ status: "not_a_bill", reason }));
    expect(fixes).toEqual({
      reason,
      replace: true,
      tryAgain: false,
      processAnyway: true,
      mismatch: null,
      retakePages: [],
      password: null,
      unreadPages: [],
    });
  });

  it("offers 'Try again' for unclear and failed documents only (S-34.14)", () => {
    expect(fixesFor(doc({ status: "unclear_image" })).tryAgain).toBe(true);
    expect(fixesFor(doc({ status: "failed" })).tryAgain).toBe(true);
    expect(fixesFor(doc({ status: "not_a_bill" })).tryAgain).toBe(false);
    expect(fixesFor(doc({ status: "password_needed" })).tryAgain).toBe(false);
  });

  it("explains a failure that has no stored reason", () => {
    expect(fixesFor(doc({ status: "failed" })).reason).toBe(
      "Something went wrong while processing — try again or replace the file",
    );
  });
});

describe("readFixReply", () => {
  it("returns the document as it now is", () => {
    const result = readFixReply(200, { id: "d1", status: "processed" });
    expect(result.ok && result.data.status).toBe("processed");
  });

  it("shows the API's message for a refused file or a conflict", () => {
    expect(readFixReply(422, { detail: "Larger than 25 MB." })).toEqual({
      ok: false,
      status: 422,
      message: "Larger than 25 MB.",
    });
    const conflict = readFixReply(409, { detail: "You already uploaded this file." });
    expect(!conflict.ok && conflict.message).toBe("You already uploaded this file.");
  });

  it("hides anything else behind a generic message", () => {
    const result = readFixReply(500, { detail: "Traceback …" });
    expect(!result.ok && result.message).toBe("Something went wrong. Try again in a moment.");
  });
});

describe("statement pages the AI model couldn't read (S-34.31)", () => {
  it("reads unread_pages from the detail, keeping only page numbers", () => {
    const parsed = parseDocumentDetail({ id: "d1", unread_pages: [16, "x", 0, 2.5, 3] });
    expect(parsed?.unreadPages).toEqual([16, 3]);
    expect(parseDocumentDetail({ id: "d1" })?.unreadPages).toEqual([]);
    expect(parseDocumentDetail({ id: "d1", corrected: true })?.corrected).toBe(true);
    expect(parseDocumentDetail({ id: "d1", corrected: "yes" })?.corrected).toBe(false);
  });

  it("offers retry and continue only while the statement is in review", () => {
    expect(fixesFor(doc({ status: "needs_review", unreadPages: [16] })).unreadPages).toEqual([16]);
    expect(fixesFor(doc({ status: "extracting", unreadPages: [16] })).unreadPages).toEqual([]);
  });

  it("names the pages on the buttons", () => {
    expect(unreadPagesActions([16])).toEqual({
      retry: "Retry page 16",
      skip: "Continue without it",
    });
    expect(unreadPagesActions([3, 16])).toEqual({
      retry: "Retry pages 3 and 16",
      skip: "Continue without them",
    });
    expect(pagesLabel([1, 3, 16])).toBe("pages 1, 3 and 16");
    expect(retryPagesUrl("d 1")).toBe("/documents/d%201/retry-pages");
    expect(skipPagesUrl("d 1")).toBe("/documents/d%201/skip-pages");
  });
});

describe("pdfAssetOptions (S-36.10)", () => {
  it("points pdf.js at its run-time data, by version", () => {
    expect(pdfAssetOptions("6.5.438")).toEqual({
      wasmUrl: "/pdfjs/6.5.438/wasm/",
      cMapUrl: "/pdfjs/6.5.438/cmaps/",
      cMapPacked: true,
      standardFontDataUrl: "/pdfjs/6.5.438/standard_fonts/",
      iccUrl: "/pdfjs/6.5.438/iccs/",
    });
  });
});
