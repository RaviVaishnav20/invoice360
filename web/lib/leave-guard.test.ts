import { describe, expect, it } from "vitest";

import { leavesPage, type LinkClick } from "./leave-guard";

const here = "https://app.test/invoices/abc?from=review";
const click = (over: Partial<LinkClick>): LinkClick => ({
  href: "/overview",
  target: null,
  download: false,
  button: 0,
  modifier: false,
  ...over,
});

describe("leavesPage", () => {
  it("is true for a plain click to another page of the app", () => {
    expect(leavesPage(click({}), here)).toBe(true);
    expect(leavesPage(click({ href: "/invoices/abc" }), here)).toBe(true);
    expect(leavesPage(click({ href: "?from=overview" }), here)).toBe(true);
    expect(leavesPage(click({ target: "_self" }), here)).toBe(true);
  });

  it("is false for the same page or a place on it", () => {
    expect(leavesPage(click({ href: "/invoices/abc?from=review" }), here)).toBe(false);
    expect(leavesPage(click({ href: "#lines" }), here)).toBe(false);
  });

  it("is false for new tabs, downloads, other sites and other buttons", () => {
    expect(leavesPage(click({ target: "_blank" }), here)).toBe(false);
    expect(leavesPage(click({ modifier: true }), here)).toBe(false);
    expect(leavesPage(click({ button: 1 }), here)).toBe(false);
    expect(leavesPage(click({ download: true }), here)).toBe(false);
    expect(leavesPage(click({ href: "https://example.com/" }), here)).toBe(false);
    expect(leavesPage(click({ href: null }), here)).toBe(false);
  });
});
