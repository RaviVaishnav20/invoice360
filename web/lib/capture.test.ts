import { describe, expect, it } from "vitest";

import {
  addPage,
  afterSent,
  canBePage,
  movePage,
  parseScanLink,
  removePage,
  retakePage,
  retakeTarget,
  uploadPlan,
  type CapturedPage,
} from "@/lib/capture";
import { MAX_FILE_BYTES, TOO_BIG_TOGETHER, TOO_LARGE } from "@/lib/upload";

const page = (id: string, size = 1000): CapturedPage => ({
  id,
  file: { name: `${id}.jpg`, size } as File,
  url: `blob:${id}`,
});

const ids = (pages: readonly CapturedPage[]) => pages.map((p) => p.id);

describe("capturing pages", () => {
  const three = [page("a"), page("b"), page("c")];

  it("adds pages at the end", () => {
    expect(ids(addPage([page("a")], page("b")))).toEqual(["a", "b"]);
  });

  it("retakes a page in its place", () => {
    const next = retakePage(three, "b", page("b2"));
    expect(ids(next)).toEqual(["a", "b2", "c"]);
  });

  it("deletes a page", () => {
    expect(ids(removePage(three, "b"))).toEqual(["a", "c"]);
  });

  it("moves a page forwards and backwards", () => {
    expect(ids(movePage(three, "a", "c"))).toEqual(["b", "c", "a"]);
    expect(ids(movePage(three, "c", "a"))).toEqual(["c", "a", "b"]);
    expect(ids(movePage(three, "a", "missing"))).toEqual(["a", "b", "c"]);
  });

  it("retakes the picked page, or else the last one", () => {
    expect(retakeTarget(three, "a")?.id).toBe("a");
    expect(retakeTarget(three, null)?.id).toBe("c");
    expect(retakeTarget(three, "gone")?.id).toBe("c");
    expect(retakeTarget([], null)).toBeNull();
  });
});

describe("canBePage", () => {
  it("takes photos and pictures, not PDFs", () => {
    expect(canBePage({ type: "image/jpeg", name: "a.jpg" })).toBe(true);
    expect(canBePage({ type: "image/png", name: "shot.png" })).toBe(true);
    expect(canBePage({ type: "", name: "IMG_1.HEIC" })).toBe(true);
    expect(canBePage({ type: "application/pdf", name: "bill.pdf" })).toBe(false);
    expect(canBePage({ type: "", name: "bill.pdf" })).toBe(false);
  });
});

describe("uploadPlan", () => {
  it("sends one photo as it is", () => {
    expect(uploadPlan([page("a")])).toMatchObject({ ok: true, combine: false, name: "a.jpg" });
  });

  it("sends several photos as one document, in their order", () => {
    const plan = uploadPlan([page("b"), page("a"), page("c")]);
    expect(plan).toMatchObject({ ok: true, combine: true, name: "3 pages · b.jpg" });
    if (plan.ok) expect(plan.files.map((f) => f.name)).toEqual(["b.jpg", "a.jpg", "c.jpg"]);
  });

  it("adds up the sizes before shrinking, when any photo was shrunk", () => {
    const shrunk = { ...page("a", 400), originalSize: 4000 };
    expect(uploadPlan([shrunk, page("b", 300)])).toMatchObject({ originalSize: 4300 });
    expect(uploadPlan([page("b", 300)])).toMatchObject({ originalSize: undefined });
  });

  it("refuses nothing, a photo that is too large, or too much together", () => {
    expect(uploadPlan([])).toEqual({ ok: false, message: "Take a photo first." });
    expect(uploadPlan([page("a", MAX_FILE_BYTES + 1)])).toEqual({ ok: false, message: TOO_LARGE });
    const big = Array.from({ length: 5 }, (_, i) => page(`p${i}`, 24 * 1024 * 1024));
    expect(uploadPlan(big)).toEqual({ ok: false, message: TOO_BIG_TOGETHER });
  });
});

describe("parseScanLink", () => {
  const id = "0b8f5c1e-3a2d-4d7e-9a1b-2c3d4e5f6a7b";
  const params = (query: string) => new URLSearchParams(query);

  it("reads the document and the page to retake", () => {
    expect(parseScanLink(params(`document=${id}&retake=2`))).toEqual({
      documentId: id,
      retakePage: 2,
    });
    expect(parseScanLink(params(`document=${id}`))).toEqual({ documentId: id, retakePage: null });
  });

  it("ignores a link that isn't well formed", () => {
    expect(parseScanLink(params(""))).toBeNull();
    expect(parseScanLink(params("document=../etc"))).toBeNull();
    expect(parseScanLink(params(`document=${id}&retake=0`))?.retakePage).toBeNull();
    expect(parseScanLink(params(`document=${id}&retake=x`))?.retakePage).toBeNull();
  });
});

describe("afterSent (S-36.10)", () => {
  it("keeps the photos added while a scan was sending, for the next send", () => {
    const sent = [page("a"), page("b")];
    const now = [...sent, page("c"), page("d")];
    expect(ids(afterSent(now, sent))).toEqual(["c", "d"]);
  });

  it("empties the strip when nothing was added", () => {
    const sent = [page("a")];
    expect(afterSent(sent, sent)).toEqual([]);
  });
});
