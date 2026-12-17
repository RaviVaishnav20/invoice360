import { describe, expect, it } from "vitest";

import { safeNextPath } from "./redirect";

describe("safeNextPath", () => {
  it("keeps a same-site path with its query", () => {
    expect(safeNextPath("/invoices?status=review")).toBe("/invoices?status=review");
  });

  it.each([
    null,
    undefined,
    "",
    "https://evil.example",
    "//evil.example",
    "/\\evil.example",
    "invoices",
    "/sign-in",
    "/sign-in?next=/x",
    "/api/auth/logout",
  ])("sends %s to the overview", (next) => {
    expect(safeNextPath(next)).toBe("/overview");
  });
});
