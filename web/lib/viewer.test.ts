import { describe, expect, it } from "vitest";

import {
  INITIAL_VIEW,
  MAX_ZOOM,
  MIN_ZOOM,
  clampPage,
  clampZoom,
  fileUrl,
  openUrl,
  pageUrl,
  parseDocumentDetail,
  rotateRight,
  viewSource,
  viewTransform,
  zoomIn,
  zoomLabel,
  zoomOut,
  type ViewerDocument,
} from "@/lib/viewer";

const doc = (over: Partial<ViewerDocument> = {}): ViewerDocument => ({
  id: "d1",
  filename: "bill.pdf",
  mime: "application/pdf",
  status: "queued",
  hasFile: true,
  pages: [],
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
    });
  });

  it("returns null without an id", () => {
    expect(parseDocumentDetail({ detail: "Document not found." })).toBeNull();
    expect(parseDocumentDetail(null)).toBeNull();
  });
});

describe("viewSource", () => {
  it("reads a PDF from its file", () => {
    expect(viewSource(doc())).toEqual({ kind: "pdf", url: "/api/documents/d1/file" });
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
