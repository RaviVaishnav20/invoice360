import { describe, expect, it } from "vitest";

import {
  pagesLabel,
  parseSplitFields,
  parseSplitParts,
  partName,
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
    expect(partsOf("o", docs)).toEqual(parts.map((p) => ({ ...p, box: null })));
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
      splitBox: null,
    });
    expect(parseSplitFields({ split_from: "", split_first_page: 0, split_last_page: 1.5 })).toEqual(
      { splitFrom: null, splitFirstPage: null, splitLastPage: null, splitBox: null },
    );
  });
});

describe("crops of several receipts (S-34.12)", () => {
  const box = (left: number) => ({ left, top: 100, right: left + 250, bottom: 900 });
  const docs = [
    { id: "photo", status: "split", splitFrom: null },
    { id: "c3", splitFrom: "photo", splitFirstPage: 1, splitLastPage: 1, splitBox: box(700) },
    { id: "c1", splitFrom: "photo", splitFirstPage: 1, splitLastPage: 1, splitBox: box(50) },
    { id: "c2", splitFrom: "photo", splitFirstPage: 1, splitLastPage: 1, splitBox: box(380) },
  ];

  it("orders crops as they are read, left to right, and names each receipt", () => {
    const crops = partsOf("photo", docs);
    expect(crops.map((p) => p.id)).toEqual(["c1", "c2", "c3"]);
    expect(crops.map((_, i) => partName(crops, i))).toEqual([
      "receipt 1",
      "receipt 2",
      "receipt 3",
    ]);
    expect(splitNote({ id: "photo", status: "split" }, docs)).toBe("Split into 3 invoices");
    expect(splitNote({ id: "c2", status: "processed", splitFrom: "photo" }, docs)).toBe(
      "Receipt 2 of 3",
    );
    expect(partOfLabel("c3", crops)).toBe("Receipt 3 of 3");
  });

  it("reads a crop's box from the detail's parts", () => {
    const parts = parseSplitParts([
      { id: "c2", split_first_page: 1, split_last_page: 1, split_box: box(380) },
      { id: "c1", split_first_page: 1, split_last_page: 1, split_box: box(50) },
    ]);
    expect(parts).toEqual([
      { id: "c1", firstPage: 1, lastPage: 1, box: box(50) },
      { id: "c2", firstPage: 1, lastPage: 1, box: box(380) },
    ]);
    expect(
      parseSplitFields({
        split_from: "photo",
        split_first_page: 1,
        split_last_page: 1,
        split_box: box(50),
      }).splitBox,
    ).toEqual(box(50));
  });
});
