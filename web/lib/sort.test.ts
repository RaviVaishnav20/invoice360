import { describe, expect, it } from "vitest";

import {
  ariaSort,
  compareValues,
  nextSortState,
  setSortParams,
  sortFromParams,
  sortRows,
  type SortColumn,
} from "@/lib/sort";

type Row = { id: string; name: string | null; amount: string | null; on: string | null };

const COLUMNS: Record<"name" | "amount" | "on", SortColumn<Row>> = {
  name: { kind: "text", value: (r) => r.name },
  amount: { kind: "number", value: (r) => r.amount },
  on: { kind: "date", value: (r) => r.on },
};

const rows: Row[] = [
  { id: "a", name: "zebra", amount: "10.50", on: "2026-03-01" },
  { id: "b", name: null, amount: null, on: null },
  { id: "c", name: "Émile", amount: "-2.00", on: "2025-12-31" },
  { id: "d", name: "apple", amount: "1,200.00", on: "2026-01-15" },
  { id: "e", name: "", amount: "9", on: "" },
];

const ids = (key: "name" | "amount" | "on", order: "asc" | "desc") =>
  sortRows(rows, COLUMNS, { key, order }).map((r) => r.id);

describe("sorting a table (S-34.13)", () => {
  it("sorts text A to Z ignoring case and accents, blanks last both ways", () => {
    expect(ids("name", "asc")).toEqual(["d", "c", "a", "b", "e"]);
    expect(ids("name", "desc")).toEqual(["a", "c", "d", "b", "e"]);
    expect(compareValues("Item 2", "item 10", "text", "asc")).toBeLessThan(0);
    expect(compareValues("ÉCOLE", "ecole", "text", "asc")).toBe(0);
  });

  it("sorts amounts low to high as numbers, not as text, blanks last both ways", () => {
    expect(ids("amount", "asc")).toEqual(["c", "e", "a", "d", "b"]);
    expect(ids("amount", "desc")).toEqual(["d", "a", "e", "c", "b"]);
    expect(compareValues(Number.NaN, 1, "number", "asc")).toBe(1);
    expect(compareValues("not a number", 1, "number", "desc")).toBe(1);
  });

  it("sorts dates old to new, blanks last both ways", () => {
    expect(ids("on", "asc")).toEqual(["c", "d", "a", "b", "e"]);
    expect(ids("on", "desc")).toEqual(["a", "d", "c", "b", "e"]);
  });

  it("keeps the order rows came in for the default and for ties", () => {
    expect(sortRows(rows, COLUMNS, null).map((r) => r.id)).toEqual(["a", "b", "c", "d", "e"]);
    const tied = [
      { id: "x", name: "same", amount: "1", on: null },
      { id: "y", name: "SAME", amount: "1", on: null },
    ];
    expect(sortRows(tied, COLUMNS, { key: "name", order: "desc" }).map((r) => r.id)).toEqual([
      "x",
      "y",
    ]);
  });

  it("goes ascending, then descending, then back to the default", () => {
    const first = nextSortState(null, "price");
    expect(first).toEqual({ key: "price", order: "asc" });
    const second = nextSortState(first, "price");
    expect(second).toEqual({ key: "price", order: "desc" });
    expect(nextSortState(second, "price")).toBeNull();
    expect(nextSortState(second, "date")).toEqual({ key: "date", order: "asc" });
  });

  it("keeps the sort in the URL, with a prefix for a second table", () => {
    const keys = ["price", "date"] as const;
    const params = setSortParams(new URLSearchParams("q=tv"), { key: "price", order: "desc" });
    expect(params.toString()).toBe("q=tv&sort=price&order=desc");
    expect(sortFromParams(params, keys)).toEqual({ key: "price", order: "desc" });
    expect(sortFromParams(new URLSearchParams("sort=secret&order=desc"), keys)).toBeNull();
    expect(sortFromParams(new URLSearchParams("sort=date&order=sideways"), keys)).toEqual({
      key: "date",
      order: "asc",
    });
    expect(setSortParams(params, null).toString()).toBe("q=tv");
    const two = setSortParams(new URLSearchParams(), { key: "date", order: "asc" }, "u-");
    expect(two.toString()).toBe("u-sort=date&u-order=asc");
    expect(sortFromParams(two, keys)).toBeNull();
    expect(sortFromParams(two, keys, "u-")).toEqual({ key: "date", order: "asc" });
  });

  it("tells screen readers the order", () => {
    expect(ariaSort({ key: "price", order: "asc" }, "price")).toBe("ascending");
    expect(ariaSort({ key: "price", order: "desc" }, "price")).toBe("descending");
    expect(ariaSort({ key: "price", order: "desc" }, "date")).toBe("none");
    expect(ariaSort(null, "date")).toBe("none");
  });
});
