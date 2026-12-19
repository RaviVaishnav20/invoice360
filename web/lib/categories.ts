// The category tree (S-13.1): parsing the API's answer and shaping it for the admin's editor.

export const PURCHASE_NATURES = [
  "durable",
  "consumable",
  "dining",
  "service",
  "travel",
  "fee",
] as const;

export type PurchaseNature = (typeof PURCHASE_NATURES)[number];

export const NATURE_LABELS: Record<PurchaseNature, string> = {
  durable: "Durable",
  consumable: "Consumable",
  dining: "Dining",
  service: "Service",
  travel: "Travel",
  fee: "Fee",
};

export type Category = {
  id: string;
  parentId: string | null;
  name: string;
  nature: PurchaseNature;
  position: number;
};

export type CategoryNode = Category & { depth: number; children: CategoryNode[] };

const isNature = (v: unknown): v is PurchaseNature =>
  typeof v === "string" && (PURCHASE_NATURES as readonly string[]).includes(v);

/** `GET /categories` → Category[]; rows that don't fit are dropped. */
export function parseCategories(body: unknown): Category[] {
  if (!Array.isArray(body)) return [];
  return body.flatMap((c: Record<string, unknown>) => {
    if (typeof c?.id !== "string" || typeof c.name !== "string") return [];
    if (!isNature(c.default_purchase_nature)) return [];
    return [
      {
        id: c.id,
        parentId: typeof c.parent_id === "string" ? c.parent_id : null,
        name: c.name,
        nature: c.default_purchase_nature,
        position: typeof c.position === "number" ? c.position : 0,
      },
    ];
  });
}

/** The flat list as a tree, siblings by position then name. A row whose parent is missing goes
 * to the top level, so nothing is hidden. */
export function buildTree(categories: Category[]): CategoryNode[] {
  const ids = new Set(categories.map((c) => c.id));
  const byParent = new Map<string | null, Category[]>();
  for (const c of categories) {
    const parent = c.parentId && ids.has(c.parentId) ? c.parentId : null;
    byParent.set(parent, [...(byParent.get(parent) ?? []), c]);
  }
  const order = (a: Category, b: Category) =>
    a.position - b.position || a.name.localeCompare(b.name);
  const seen = new Set<string>();
  const grow = (parent: string | null, depth: number): CategoryNode[] =>
    (byParent.get(parent) ?? [])
      .slice()
      .sort(order)
      .filter((c) => !seen.has(c.id) && seen.add(c.id))
      .map((c) => ({ ...c, depth, children: grow(c.id, depth + 1) }));
  return grow(null, 0);
}

/** Every node, depth first: the order the editor and a parent picker show them in. */
export function flatten(tree: CategoryNode[]): CategoryNode[] {
  return tree.flatMap((n) => [n, ...flatten(n.children)]);
}

/** The parents `id` may move under: every category except itself and those below it. */
export function parentChoices(tree: CategoryNode[], id: string | null): CategoryNode[] {
  const prune = (nodes: CategoryNode[]): CategoryNode[] =>
    nodes.filter((n) => n.id !== id).map((n) => ({ ...n, children: prune(n.children) }));
  return flatten(prune(tree));
}

/** "Groceries › Dairy". */
export function pathOf(categories: Category[], id: string): string {
  const byId = new Map(categories.map((c) => [c.id, c]));
  const names: string[] = [];
  let current = byId.get(id);
  while (current && names.length <= categories.length) {
    names.unshift(current.name);
    current = current.parentId ? byId.get(current.parentId) : undefined;
  }
  return names.join(" › ");
}
