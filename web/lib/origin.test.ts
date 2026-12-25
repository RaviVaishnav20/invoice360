import { describe, expect, it } from "vitest";

import { backHref as invoicesBackHref } from "./invoice-detail";
import {
  MAX_ORIGIN_LENGTH,
  backTarget,
  markReturn,
  originLabel,
  originQuery,
  readSnapshot,
  safeOrigin,
  saveSnapshot,
  snapshotKey,
  takeReturn,
  withFrom,
  type KeyStore,
} from "./origin";
import { TRANSACTIONS_HREF, backHref as transactionsBackHref } from "./transactions";

function fakeStore(): KeyStore & { data: Map<string, string> } {
  const data = new Map<string, string>();
  return {
    data,
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => void data.set(key, value),
    removeItem: (key) => void data.delete(key),
  };
}

describe("backTarget from each kind of origin", () => {
  it.each([
    ["/upload?doc=d1", "/statements", "/upload?doc=d1", "Back to upload"],
    [
      "/invoices?status=needs_review&page=2",
      "/invoices",
      "/invoices?status=needs_review&page=2",
      "Back to invoices",
    ],
    ["/accounts", "/statements", "/accounts", "Back to accounts and statements"],
    ["/overview?from=2026-01-01", "/invoices", "/overview?from=2026-01-01", "Back to overview"],
    ["/scan?document=d1", "/statements", "/scan?document=d1", "Back to scan"],
    [
      "/statements/s1?from=%2Fupload",
      "/invoices",
      "/statements/s1?from=%2Fupload",
      "Back to statement",
    ],
    ["/invoices/i1", "/invoices", "/invoices/i1", "Back to invoice"],
    ["/invoices/review", "/invoices", "/invoices/review", "Back to review queue"],
    ["/insights/trips/t1", "/invoices", "/insights/trips/t1", "Back to trip"],
    ["/recurring", "/recurring", "/recurring", "Back to recurring"],
    [
      `${TRANSACTIONS_HREF}?q=noon`,
      TRANSACTIONS_HREF,
      `${TRANSACTIONS_HREF}?q=noon`,
      "Back to transactions",
    ],
    ["/invoice-types", "/invoice-types", "/invoice-types", "Back to invoice types"],
  ])("from %s", (from, home, href, label) => {
    expect(backTarget(from, home)).toEqual({ href, label });
  });

  it("goes to the home tab without an origin (a notification, an email, a new tab)", () => {
    expect(backTarget(null, "/accounts")).toEqual({
      href: "/accounts",
      label: "Back to accounts and statements",
    });
    expect(backTarget("", "/insights")).toEqual({ href: "/insights", label: "Back to insights" });
    expect(backTarget(undefined, "/recurring")).toEqual({
      href: "/recurring",
      label: "Back to recurring",
    });
  });

  it("reads the older bare query as the home list's, through the list's own reader", () => {
    expect(backTarget("status=failed&page=2", "/invoices", invoicesBackHref)).toEqual({
      href: "/invoices?status=failed&page=2",
      label: "Back to invoices",
    });
    expect(
      backTarget("next=//evil.example&q=noon", TRANSACTIONS_HREF, transactionsBackHref).href,
    ).toBe(`${TRANSACTIONS_HREF}?q=noon`);
    expect(backTarget("view=all", "/assets").href).toBe("/assets?view=all");
  });

  it.each([
    "//evil.example/upload",
    "https://evil.example/upload",
    "/\\evil.example",
    "/upload\\x",
    "/sign-in?next=/upload",
    "/api/documents",
    "/nowhere",
    "/upload/../api/x",
    "/upload#top",
    "/upload\n",
    `/upload?q=${"x".repeat(MAX_ORIGIN_LENGTH)}`,
  ])("refuses %j and goes home", (from) => {
    expect(backTarget(from, "/accounts")).toEqual({
      href: "/accounts",
      label: "Back to accounts and statements",
    });
  });
});

describe("safeOrigin and originLabel", () => {
  it("keeps the path and query of a page of the app", () => {
    expect(safeOrigin("/upload?doc=abc")).toBe("/upload?doc=abc");
    expect(safeOrigin("/contracts/c1")).toBe("/contracts/c1");
    expect(safeOrigin("/statements")).toBe("/statements");
  });

  it("names a detail page before the tab it sits under", () => {
    expect(originLabel("/accounts/transactions/t1")).toBe("transaction");
    expect(originLabel("/recurring/products/p1")).toBe("product");
    expect(originLabel("/assets/a1")).toBe("asset");
    expect(originLabel("/assets")).toBe("assets");
    expect(originLabel("/nowhere")).toBeNull();
  });
});

describe("withFrom", () => {
  it("adds the origin as `from`, keeping the link's own query", () => {
    expect(withFrom("/statements/s1", "/upload?doc=d1")).toBe(
      "/statements/s1?from=%2Fupload%3Fdoc%3Dd1",
    );
    expect(withFrom("/invoices/i1?tab=lines", "/overview")).toBe(
      "/invoices/i1?tab=lines&from=%2Foverview",
    );
  });

  it("round-trips through backTarget", () => {
    const href = withFrom("/statements/s1", "/upload?doc=d1");
    const from = new URLSearchParams(href.split("?")[1]).get("from");
    expect(backTarget(from, "/accounts")).toEqual({
      href: "/upload?doc=d1",
      label: "Back to upload",
    });
  });

  it("leaves the link alone for an origin that isn't a page of the app", () => {
    expect(withFrom("/statements/s1", "//evil.example")).toBe("/statements/s1");
    expect(withFrom("/statements/s1", null)).toBe("/statements/s1");
  });
});

describe("originQuery", () => {
  it("gives the query only when the origin is that list", () => {
    expect(originQuery("/invoices?status=needs_review", "/invoices")?.get("status")).toBe(
      "needs_review",
    );
    expect(originQuery("/invoices/i1", "/invoices")).toBeNull();
    expect(originQuery(null, "/invoices")).toBeNull();
  });
});

describe("the place a page was left", () => {
  it("is kept per URL, whatever the order of its query", () => {
    const store = fakeStore();
    saveSnapshot(store, "/invoices?status=failed&page=2", { scrollY: 840, extra: ["b1"] });
    expect(readSnapshot(store, "/invoices?page=2&status=failed")).toEqual({
      scrollY: 840,
      extra: ["b1"],
    });
    expect(readSnapshot(store, "/invoices?page=3&status=failed")).toBeNull();
    expect(snapshotKey("/a?b=1&a=2")).toBe(snapshotKey("/a?a=2&b=1"));
  });

  it("ignores what isn't a place", () => {
    const store = fakeStore();
    store.setItem(snapshotKey("/upload"), "not json");
    expect(readSnapshot(store, "/upload")).toBeNull();
    store.setItem(snapshotKey("/upload"), JSON.stringify({ scrollY: -5 }));
    expect(readSnapshot(store, "/upload")).toBeNull();
  });

  it("is restored only once after Back marks the page", () => {
    const store = fakeStore();
    expect(takeReturn(store, "/upload?doc=d1")).toBe(false);
    markReturn(store, "/upload?doc=d1");
    expect(takeReturn(store, "/upload?doc=d1")).toBe(true);
    expect(takeReturn(store, "/upload?doc=d1")).toBe(false);
  });

  it("survives storage that refuses to work", () => {
    const broken: KeyStore = {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("full");
      },
      removeItem: () => {
        throw new Error("blocked");
      },
    };
    expect(() => saveSnapshot(broken, "/upload", { scrollY: 1 })).not.toThrow();
    expect(readSnapshot(broken, "/upload")).toBeNull();
    expect(() => markReturn(broken, "/upload")).not.toThrow();
    expect(takeReturn(broken, "/upload")).toBe(false);
  });
});
