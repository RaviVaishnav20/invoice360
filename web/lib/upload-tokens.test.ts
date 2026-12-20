import { describe, expect, it } from "vitest";

import {
  labelProblem,
  parseNewToken,
  parseTokenList,
  shortcutUploadUrl,
} from "@/lib/upload-tokens";

describe("parsing", () => {
  it("reads a token list", () => {
    expect(
      parseTokenList([
        { id: "1", label: "iPhone", created_at: "2026-12-21T10:00:00Z", last_used_at: null },
      ]),
    ).toEqual([{ id: "1", label: "iPhone", createdAt: "2026-12-21T10:00:00Z", lastUsedAt: null }]);
    expect(parseTokenList(null)).toEqual([]);
  });

  it("reads a new token with its value", () => {
    const made = parseNewToken({ id: "1", label: "x", created_at: "t", token: "i360_abc" });
    expect(made.token).toBe("i360_abc");
    expect(made.lastUsedAt).toBeNull();
  });
});

describe("labelProblem", () => {
  it("needs a short name", () => {
    expect(labelProblem("  ")).toMatch(/Enter a name/);
    expect(labelProblem("x".repeat(101))).toMatch(/at most 100/);
    expect(labelProblem("Asha's iPhone")).toBeNull();
  });
});

describe("shortcutUploadUrl", () => {
  it("uses the app's own hostname", () => {
    expect(shortcutUploadUrl("https://invoices.example.com/")).toBe(
      "https://invoices.example.com/api/upload-token/documents",
    );
  });
});
