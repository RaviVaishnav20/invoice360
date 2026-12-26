import { describe, expect, it } from "vitest";

import { TABS, allowedWhileViewing, desktopTabs, isActive, tabByHref, tabsFor } from "./nav";

const labels = (role: "user" | "admin") => tabsFor(role).map((t) => t.label);

describe("tabsFor", () => {
  it("hides the admin tabs from a user", () => {
    expect(labels("user")).toEqual([
      "Overview",
      "Invoices",
      "Scan",
      "Upload",
      "Email",
      "Assets",
      "Recurring",
      "Insights",
      "Travel",
      "Accounts and statements",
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

  it("shows only the spending tabs while viewing as a user", () => {
    expect(tabsFor("admin", true).map((t) => t.label)).toEqual([
      "Overview",
      "Invoices",
      "Recurring",
      "Insights",
    ]);
  });
});

describe("phone and desktop", () => {
  it("puts Scan on the phone bar and Upload under More", () => {
    const primary = tabsFor("user")
      .filter((t) => t.primary)
      .map((t) => t.label);
    expect(primary).toEqual(["Overview", "Invoices", "Scan", "Insights"]);
    expect(tabByHref("/upload").primary).toBeFalsy();
  });

  it("keeps Scan out of the desktop sidebar, with Upload in it", () => {
    const labels = desktopTabs(tabsFor("user")).map((t) => t.label);
    expect(labels).not.toContain("Scan");
    expect(labels).toContain("Upload");
  });
});

describe("allowedWhileViewing", () => {
  it.each(["/overview", "/invoices", "/invoices/abc", "/recurring", "/insights"])(
    "allows %s",
    (path) => {
      expect(allowedWhileViewing(path)).toBe(true);
    },
  );
  it.each([
    "/scan",
    "/upload",
    "/email",
    "/settings",
    "/admin",
    "/categories",
    "/invoices/review",
    "/invoice-types",
    "/assets",
    "/travel",
    "/assets/abc",
    "/accounts",
  ])("closes %s", (path) => {
    expect(allowedWhileViewing(path)).toBe(false);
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
