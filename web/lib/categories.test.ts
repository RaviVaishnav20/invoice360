import { describe, expect, it } from "vitest";

import { buildTree, flatten, parentChoices, parseCategories, pathOf } from "./categories";

const rows = [
  {
    id: "e",
    parent_id: null,
    name: "Electronics",
    default_purchase_nature: "durable",
    position: 1,
  },
  {
    id: "g",
    parent_id: null,
    name: "Groceries",
    default_purchase_nature: "consumable",
    position: 0,
  },
  { id: "l", parent_id: "e", name: "Laptop", default_purchase_nature: "durable", position: 0 },
  { id: "c", parent_id: "l", name: "Chargers", default_purchase_nature: "durable", position: 0 },
  { id: "d", parent_id: "g", name: "Dairy", default_purchase_nature: "consumable", position: 0 },
];

describe("parseCategories", () => {
  it("maps the API answer and drops rows that don't fit", () => {
    expect(
      parseCategories([
        rows[0],
        { id: "x", name: "Bad", default_purchase_nature: "luxury" },
        { id: 3, name: "No id" },
      ]),
    ).toEqual([{ id: "e", parentId: null, name: "Electronics", nature: "durable", position: 1 }]);
    expect(parseCategories({})).toEqual([]);
  });
});

describe("buildTree", () => {
  it("nests children under parents, siblings in position order", () => {
    const tree = buildTree(parseCategories(rows));
    expect(tree.map((n) => n.name)).toEqual(["Groceries", "Electronics"]);
    expect(flatten(tree).map((n) => `${n.depth}:${n.name}`)).toEqual([
      "0:Groceries",
      "1:Dairy",
      "0:Electronics",
      "1:Laptop",
      "2:Chargers",
    ]);
  });

  it("puts a row with a missing parent at the top level", () => {
    const tree = buildTree(parseCategories([{ ...rows[2], parent_id: "gone" }]));
    expect(tree.map((n) => [n.name, n.depth])).toEqual([["Laptop", 0]]);
  });
});

describe("parentChoices", () => {
  it("leaves out the category and everything below it", () => {
    const tree = buildTree(parseCategories(rows));
    expect(parentChoices(tree, "e").map((n) => n.name)).toEqual(["Groceries", "Dairy"]);
    expect(parentChoices(tree, null)).toHaveLength(5);
  });
});

describe("pathOf", () => {
  it("joins the names from the top", () => {
    expect(pathOf(parseCategories(rows), "c")).toBe("Electronics › Laptop › Chargers");
  });
});
