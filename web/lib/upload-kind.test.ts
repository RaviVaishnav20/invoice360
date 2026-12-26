import { describe, expect, it } from "vitest";

import {
  KIND_CHOICES,
  KIND_STORAGE_KEY,
  kindLabel,
  parseKindChoice,
  parseUserKind,
  rememberKind,
  rememberedKind,
  uploadKind,
} from "./upload-kind";

function memory(): Storage {
  const values = new Map<string, string>();
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => void values.set(key, value),
  } as Storage;
}

describe("the picker's choices", () => {
  it("starts with detect automatically and hides investment until it is built", () => {
    expect(KIND_CHOICES.map((c) => c.label)).toEqual([
      "Detect automatically",
      "Invoice or receipt",
      "Bank or card statement",
      "Flight or travel document",
      "Contract",
      "Other",
    ]);
    expect(KIND_CHOICES.some((c) => c.value === "investment")).toBe(false);
  });

  it("sends no kind for detect automatically", () => {
    expect(uploadKind("auto")).toBeNull();
    expect(uploadKind("statement")).toBe("statement");
  });
});

describe("remembering the choice", () => {
  it("is detect automatically on a new device", () => {
    expect(rememberedKind(memory())).toBe("auto");
  });

  it("remembers the last choice", () => {
    const store = memory();
    rememberKind(store, "statement");
    expect(store.getItem(KIND_STORAGE_KEY)).toBe("statement");
    expect(rememberedKind(store)).toBe("statement");
    rememberKind(store, "auto");
    expect(rememberedKind(store)).toBe("auto");
  });

  it("forgets a choice that is no longer offered", () => {
    const store = memory();
    store.setItem(KIND_STORAGE_KEY, "investment");
    expect(rememberedKind(store)).toBe("auto");
  });

  it("survives storage being off", () => {
    const off = {
      getItem: () => {
        throw new Error("off");
      },
      setItem: () => {
        throw new Error("off");
      },
    } as unknown as Storage;
    expect(rememberedKind(off)).toBe("auto");
    expect(() => rememberKind(off, "invoice")).not.toThrow();
    expect(rememberedKind(null)).toBe("auto");
  });
});

describe("kinds from the API", () => {
  it("reads known kinds and labels them", () => {
    expect(parseUserKind("travel")).toBe("travel");
    expect(parseUserKind("investment")).toBe("investment");
    expect(parseUserKind("receipt")).toBeNull();
    expect(parseUserKind(null)).toBeNull();
    expect(kindLabel("statement")).toBe("Bank or card statement");
    expect(kindLabel(null)).toBe("Detect automatically");
    expect(parseKindChoice("bogus")).toBe("auto");
  });
});
