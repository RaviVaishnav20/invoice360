import { describe, expect, it } from "vitest";

import { EXPORT_OPTIONS, exportHref } from "@/lib/export";

describe("exportHref", () => {
  it("points at the API through the pass-through", () => {
    expect(exportHref("xlsx")).toBe("/api/export.xlsx");
    expect(exportHref("zip")).toBe("/api/export.zip");
  });
});

describe("EXPORT_OPTIONS", () => {
  it("offers Excel first, then CSV", () => {
    expect(EXPORT_OPTIONS.map((o) => o.format)).toEqual(["xlsx", "zip"]);
    expect(EXPORT_OPTIONS.map((o) => exportHref(o.format))).toEqual([
      "/api/export.xlsx",
      "/api/export.zip",
    ]);
  });
});
