import { describe, expect, it } from "vitest";

import { applyStatusEvent, parseStatusEvent, type StatusEvent } from "./events";

describe("parseStatusEvent", () => {
  it("reads a status change", () => {
    const data = JSON.stringify({
      document_id: "d1",
      batch_id: "b1",
      from_status: "queued",
      to_status: "preprocessing",
      at: "2026-12-17T10:00:00+00:00",
    });
    expect(parseStatusEvent(data)).toEqual({
      documentId: "d1",
      batchId: "b1",
      fromStatus: "queued",
      toStatus: "preprocessing",
      at: "2026-12-17T10:00:00+00:00",
    });
  });

  it("allows a first event with no previous status", () => {
    const data = JSON.stringify({ document_id: "d1", from_status: null, to_status: "queued" });
    expect(parseStatusEvent(data)).toMatchObject({
      batchId: null,
      fromStatus: null,
      toStatus: "queued",
      at: "",
    });
  });

  it.each(["not json", "null", "[]", '{"to_status":"queued"}', '{"document_id":"d1"}'])(
    "drops %s",
    (data) => {
      expect(parseStatusEvent(data)).toBeNull();
    },
  );
});

describe("applyStatusEvent", () => {
  const docs = [
    { id: "a", status: "queued", name: "a.jpg" },
    { id: "b", status: "processed", name: "b.jpg" },
  ];
  const event = (documentId: string, toStatus: string): StatusEvent => ({
    documentId,
    batchId: null,
    fromStatus: null,
    toStatus,
    at: "",
  });

  it("updates the document's status and keeps the rest", () => {
    const result = applyStatusEvent(docs, event("a", "quality"));
    expect(result.known).toBe(true);
    expect(result.docs).toEqual([{ id: "a", status: "quality", name: "a.jpg" }, docs[1]]);
    expect(result.docs[1]).toBe(docs[1]);
  });

  it("reports an unknown document and returns the list unchanged", () => {
    const result = applyStatusEvent(docs, event("zzz", "queued"));
    expect(result).toEqual({ docs, known: false });
    expect(result.docs).toBe(docs);
  });
});
