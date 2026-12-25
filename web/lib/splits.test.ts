import { describe, expect, it } from "vitest";

import {
  pagesLabel,
  parseSplitFields,
  partOfLabel,
  partsOf,
  splitIntoLabel,
  splitNote,
} from "./splits";

const parts = [
  { id: "a", firstPage: 1, lastPage: 2 },
  { id: "b", firstPage: 3, lastPage: 3 },
];

describe("split labels (S-34.11)", () => {
  it("names a part's pages", () => {
    expect(pagesLabel({ firstPage: 2, lastPage: 2 })).toBe("page 2");
    expect(pagesLabel({ firstPage: 1, lastPage: 3 })).toBe("pages 1-3");
  });

  it("says how many invoices a document was split into", () => {
    expect(splitIntoLabel(4)).toBe("Split into 4 invoices");
    expect(splitIntoLabel(1)).toBe("Split into 1 invoice");
  });

  it("says which part a part is, or nothing when it isn't one of them", () => {
    expect(partOfLabel("b", parts)).toBe("Part 2 of 2 · page 3");
    expect(partOfLabel("a", parts)).toBe("Part 1 of 2 · pages 1-2");
    expect(partOfLabel("x", parts)).toBeNull();
  });

  it("finds the parts of an original among the batch's documents, in page order", () => {
    const docs = [
      { id: "o", splitFrom: null },
      { id: "b", splitFrom: "o", splitFirstPage: 3, splitLastPage: 3 },
      { id: "a", splitFrom: "o", splitFirstPage: 1, splitLastPage: 2 },
      { id: "z", splitFrom: "other", splitFirstPage: 1, splitLastPage: 1 },
      { id: "broken", splitFrom: "o", splitFirstPage: null, splitLastPage: 1 },
    ];
    expect(partsOf("o", docs)).toEqual(parts);
    expect(splitNote({ id: "o", status: "split" }, docs)).toBe("Split into 2 invoices");
    expect(splitNote({ id: "a", status: "processed", splitFrom: "o" }, docs)).toBe(
      "Part 1 of 2 · pages 1-2",
    );
    expect(splitNote({ id: "q", status: "processed" }, docs)).toBeNull();
  });

  it("reads the split columns, dropping values that don't fit", () => {
    expect(parseSplitFields({ split_from: "o", split_first_page: 2, split_last_page: 3 })).toEqual({
      splitFrom: "o",
      splitFirstPage: 2,
      splitLastPage: 3,
    });
    expect(parseSplitFields({ split_from: "", split_first_page: 0, split_last_page: 1.5 })).toEqual(
      { splitFrom: null, splitFirstPage: null, splitLastPage: null },
    );
  });
});
