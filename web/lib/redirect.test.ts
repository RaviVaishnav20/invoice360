import { describe, expect, it } from "vitest";

import { safeNextPath } from "./redirect";

const ORIGIN = "https://invoices.example";

describe("safeNextPath", () => {
  it.each([
    ["/invoices?status=review", "/invoices?status=review"],
    ["/overview", "/overview"],
    ["/invoices/42#items", "/invoices/42#items"],
    ["/assets?q=a%20b&sort=date", "/assets?q=a%20b&sort=date"],
  ])("keeps the same-site path %s", (next, want) => {
    expect(safeNextPath(next, ORIGIN)).toBe(want);
  });

  it.each([
    null,
    undefined,
    "",
    "https://evil.example",
    "//evil.example",
    "/\\evil.example",
    "/\\/evil.example",
    "\\\\evil.example",
    "/\t/evil.example/login",
    "/\n/evil.example",
    "/\r/evil.example",
    "/\u0000/evil.example",
    "javascript:alert(1)",
    "invoices",
    "/sign-in",
    "/sign-in?next=/x",
    "/api/auth/logout",
    "/./sign-in",
  ])("sends %j to the overview", (next) => {
    expect(safeNextPath(next, ORIGIN)).toBe("/overview");
  });

  it("refuses the review's reproduction once the query string is decoded", () => {
    const next = new URLSearchParams("next=%2F%09%2Fevil.example%2Flogin").get("next");
    expect(safeNextPath(next, ORIGIN)).toBe("/overview");
  });

  it("uses the page's own origin by default", () => {
    expect(safeNextPath("/invoices")).toBe("/invoices");
    expect(safeNextPath("/\t/evil.example")).toBe("/overview");
  });
});
