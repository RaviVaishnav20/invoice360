import { describe, expect, it } from "vitest";

import { fromInput, isClutter, walkEntries } from "./folder";

const file = (name: string, path = ""): File => {
  const f = new File(["x"], name);
  if (path) Object.defineProperty(f, "webkitRelativePath", { value: path });
  return f;
};

describe("isClutter", () => {
  it.each([
    [".DS_Store", true],
    ["bills/.DS_Store", true],
    ["bills/.hidden/a.jpg", true],
    ["__MACOSX/bills/._a.jpg", true],
    ["bills/Thumbs.db", true],
    ["bills/desktop.ini", true],
    ["", true],
    ["bills/2023/a.jpg", false],
    ["a.pdf", false],
    ["bills/my.receipt.jpg", false],
  ])("%s → %s", (path, expected) => {
    expect(isClutter(path)).toBe(expected);
  });
});

describe("fromInput", () => {
  it("names folder files by their path and leaves clutter out", () => {
    const picked = fromInput([
      file("a.jpg", "bills/2023/a.jpg"),
      file(".DS_Store", "bills/.DS_Store"),
      file("b.pdf"),
    ]);
    expect(picked.map((p) => p.name)).toEqual(["bills/2023/a.jpg", "b.pdf"]);
  });
});

type Fake = Parameters<typeof walkEntries>[0][number];

const fileEntry = (fullPath: string): Fake => ({
  isFile: true,
  isDirectory: false,
  name: fullPath.split("/").pop() ?? "",
  fullPath,
  file: (ok) => ok(new File(["x"], fullPath.split("/").pop() ?? "")),
});

const folderEntry = (fullPath: string, children: Fake[]): Fake => ({
  isFile: false,
  isDirectory: true,
  name: fullPath.split("/").pop() ?? "",
  fullPath,
  // Gives its entries in chunks of two, then none, like a browser does in chunks of 100.
  createReader: () => {
    let at = 0;
    return {
      readEntries: (ok) => {
        ok(children.slice(at, at + 2));
        at += 2;
      },
    };
  },
});

describe("walkEntries", () => {
  it("walks dropped folders depth-first, reading every chunk, without clutter", async () => {
    const picked = await walkEntries([
      folderEntry("/bills", [
        fileEntry("/bills/a.jpg"),
        folderEntry("/bills/2023", [
          fileEntry("/bills/2023/b.pdf"),
          fileEntry("/bills/2023/c.png"),
        ]),
        fileEntry("/bills/.DS_Store"),
        folderEntry("/bills/.git", [fileEntry("/bills/.git/HEAD")]),
        fileEntry("/bills/d.zip"),
      ]),
      fileEntry("/loose.heic"),
    ]);
    expect(picked.map((p) => p.name)).toEqual([
      "bills/a.jpg",
      "bills/2023/b.pdf",
      "bills/2023/c.png",
      "bills/d.zip",
      "loose.heic",
    ]);
  });
});
