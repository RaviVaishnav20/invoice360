import { describe, expect, it } from "vitest";

import { shareNotice } from "@/lib/share";

const notice = (query: string) => shareNotice(new URLSearchParams(query));

describe("shareNotice", () => {
  it("says nothing when the page wasn't opened by a share", () => {
    expect(notice("")).toBeNull();
    expect(notice("batch=1")).toBeNull();
    expect(notice("shared=abc")).toBeNull();
  });

  it("counts what was added", () => {
    expect(notice("shared=1&rejected=0")).toEqual({ tone: "ok", text: "1 shared document added." });
    expect(notice("shared=3")).toEqual({ tone: "ok", text: "3 shared documents added." });
  });

  it("names skipped files", () => {
    expect(notice("shared=2&rejected=1")).toEqual({
      tone: "error",
      text: "2 shared documents added. 1 file was skipped.",
    });
  });

  it("explains when nothing was added", () => {
    expect(notice("shared=0&rejected=2")?.text).toMatch(/^Nothing was added/);
    expect(notice("shared=failed")?.tone).toBe("error");
  });
});
