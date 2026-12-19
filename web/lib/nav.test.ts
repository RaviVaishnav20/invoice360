import { describe, expect, it } from "vitest";

import { TABS, isActive, tabByHref, tabsFor } from "./nav";

const labels = (role: "user" | "admin") => tabsFor(role).map((t) => t.label);

describe("tabsFor", () => {
  it("hides the admin tabs from a user", () => {
    expect(labels("user")).toEqual([
      "Overview",
      "Invoices",
      "Upload",
      "Assets",
      "Recurring",
      "Insights",
      "Settings",
    ]);
  });

  it("shows the admin tabs to an admin, last", () => {
    expect(labels("admin").slice(-4)).toEqual([
      "Invoice types",
      "Exchange rates",
      "Categories",
      "Admin",
    ]);
    expect(labels("admin")).toHaveLength(TABS.length);
  });
});

describe("isActive", () => {
  const invoices = tabByHref("/invoices");
  it("matches the tab and pages below it", () => {
    expect(isActive(invoices, "/invoices")).toBe(true);
    expect(isActive(invoices, "/invoices/123")).toBe(true);
  });
  it("doesn't match a different path with the same prefix", () => {
    expect(isActive(invoices, "/invoices-old")).toBe(false);
    expect(isActive(tabByHref("/admin"), "/overview")).toBe(false);
  });
});

it("every tab has a milestone for its placeholder", () => {
  for (const tab of TABS) expect(tab.milestone).toMatch(/^M\d$/);
});

it("tabByHref refuses an unknown tab", () => {
  expect(() => tabByHref("/nope")).toThrow();
});
