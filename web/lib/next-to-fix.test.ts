import { describe, expect, it } from "vitest";

import { PAGE_SIZE } from "./invoices";
import {
  hasMorePages,
  originFilters,
  pickNext,
  rememberList,
  rememberedList,
  reviewListPaths,
} from "./next-to-fix";
import type { KeyStore } from "./origin";

function fakeStore(): KeyStore {
  const data = new Map<string, string>();
  return {
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => void data.set(key, value),
    removeItem: (key) => void data.delete(key),
  };
}

describe("pickNext", () => {
  const order = ["a", "b", "c", "d", "e"];

  it("opens the next one after the current that still needs review", () => {
    expect(pickNext("b", order, ["a", "d", "e"])).toBe("d");
  });

  it("skips the current one when it still shows in the list", () => {
    expect(pickNext("b", order, ["b", "c"])).toBe("c");
  });

  it("goes back to the first one still waiting when none come after", () => {
    expect(pickNext("e", order, ["a", "c"])).toBe("a");
  });

  it("takes the first one waiting when the list wasn't remembered", () => {
    expect(pickNext("x", [], ["c", "a"])).toBe("c");
  });

  it("is null when nothing is left to fix", () => {
    expect(pickNext("b", order, [])).toBeNull();
    expect(pickNext("b", order, ["b"])).toBeNull();
  });
});

describe("originFilters", () => {
  it("offers Next to fix only for the Invoices list", () => {
    expect(originFilters("/invoices?category=dining&sort=total")).toMatchObject({
      category: "dining",
      sort: "total",
    });
    expect(originFilters("/invoices")).not.toBeNull();
    expect(originFilters("/overview")).toBeNull();
    expect(originFilters("/invoices/i1")).toBeNull();
    expect(originFilters("status=needs_review")).toBeNull();
    expect(originFilters(null)).toBeNull();
  });
});

describe("reviewListPaths", () => {
  it("keeps the list's filters and sort, asks for what needs review, from the first page", () => {
    const filters = originFilters("/invoices?category=dining&status=processed&sort=total&page=4")!;
    const paths = reviewListPaths(filters, 2);
    expect(paths).toHaveLength(2);
    const first = new URLSearchParams(paths[0].split("?")[1]);
    expect(first.get("status")).toBe("needs_review");
    expect(first.get("category")).toBe("dining");
    expect(first.get("sort")).toBe("total");
    expect(first.get("offset")).toBe("0");
    expect(new URLSearchParams(paths[1].split("?")[1]).get("offset")).toBe(String(PAGE_SIZE));
  });

  it("reads another page only while more may be waiting", () => {
    expect(hasMorePages(PAGE_SIZE, 1)).toBe(false);
    expect(hasMorePages(PAGE_SIZE + 1, 1)).toBe(true);
  });
});

describe("the remembered list", () => {
  it("is kept per list, whatever the order of its query", () => {
    const store = fakeStore();
    rememberList(store, "/invoices?status=needs_review&page=2", ["a", "b"]);
    expect(rememberedList(store, "/invoices?page=2&status=needs_review")).toEqual(["a", "b"]);
    expect(rememberedList(store, "/invoices")).toEqual([]);
  });

  it("is empty when what was kept isn't a list of ids", () => {
    const store = fakeStore();
    rememberList(store, "/invoices", ["a"]);
    store.setItem("i360:list:/invoices", "{bad");
    expect(rememberedList(store, "/invoices")).toEqual([]);
  });
});
