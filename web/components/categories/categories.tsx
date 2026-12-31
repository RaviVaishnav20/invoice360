"use client";

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { Pencil, Plus, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { callApi } from "@/lib/api";
import {
  NATURE_LABELS,
  PURCHASE_NATURES,
  buildTree,
  flatten,
  parentChoices,
  parseCategories,
  type Category,
  type CategoryNode,
  type PurchaseNature,
} from "@/lib/categories";

type Result = { ok: boolean; message?: string };

/** The admin's Categories tab (S-13.1): the tree every user's spending is grouped by. */
export function Categories() {
  const [categories, setCategories] = useState<Category[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);

  const tree = useMemo(() => buildTree(categories ?? []), [categories]);

  const load = useCallback(async () => {
    const result = await callApi<unknown>("GET", "/categories");
    if (result.ok) setCategories(parseCategories(result.data));
    else setError(result.message);
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loads once on mount
    void load();
  }, [load]);

  async function change(call: () => Promise<Result>, done: string): Promise<boolean> {
    setBusy(true);
    setError(null);
    setNotice(null);
    const result = await call();
    setBusy(false);
    if (!result.ok) {
      setError(result.message ?? "Something went wrong.");
      return false;
    }
    setNotice(done);
    await load();
    return true;
  }

  return (
    <div className="flex flex-col gap-section">
      <div>
        <h1 className="page-title">Categories</h1>
        <p className="text-sm text-muted-foreground">
          Every user&apos;s spending is grouped by this tree. The purchase type is what a line item
          in the category counts as unless something better is known.
        </p>
      </div>

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="text-sm text-muted-foreground">
          {notice}
        </p>
      )}

      <AddCard
        tree={tree}
        busy={busy}
        onAdd={(name, nature, parentId) =>
          change(
            () =>
              callApi("POST", "/admin/categories", {
                name,
                default_purchase_nature: nature,
                parent_id: parentId,
              }),
            `Added ${name}.`,
          )
        }
      />

      <Card>
        <CardHeader>
          <CardTitle>Tree</CardTitle>
          <CardDescription>
            A category with sub-categories can&apos;t be removed: remove or move them first.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <ul
            className="flex flex-col divide-y rounded-xl border surface-card"
            aria-busy={categories === null}
          >
            {flatten(tree).map((node) =>
              editing === node.id ? (
                <EditRow
                  key={node.id}
                  node={node}
                  tree={tree}
                  busy={busy}
                  onCancel={() => setEditing(null)}
                  onSave={async (patch) => {
                    const saved = await change(
                      () =>
                        callApi("PATCH", `/admin/categories/${encodeURIComponent(node.id)}`, patch),
                      `Saved ${patch.name}.`,
                    );
                    if (saved) setEditing(null);
                  }}
                />
              ) : (
                <li
                  key={node.id}
                  data-testid="category-row"
                  className="flex items-center gap-2 px-4 py-2 text-sm"
                  style={{ paddingLeft: `${1 + node.depth * 1.5}rem` }}
                >
                  <span className={node.depth === 0 ? "font-semibold" : undefined}>
                    {node.name}
                  </span>
                  <span className="text-xs text-muted-foreground">
                    {NATURE_LABELS[node.nature]}
                  </span>
                  <span className="ml-auto flex gap-1">
                    <Button
                      type="button"
                      variant="ghost"
                      disabled={busy}
                      aria-label={`Edit ${node.name}`}
                      onClick={() => setEditing(node.id)}
                    >
                      <Pencil aria-hidden />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      disabled={busy || node.children.length > 0}
                      aria-label={`Remove ${node.name}`}
                      onClick={() => {
                        if (!window.confirm(`Remove ${node.name}?`)) return;
                        void change(
                          () =>
                            callApi("DELETE", `/admin/categories/${encodeURIComponent(node.id)}`),
                          `Removed ${node.name}.`,
                        );
                      }}
                    >
                      <Trash2 aria-hidden />
                    </Button>
                  </span>
                </li>
              ),
            )}
            {categories?.length === 0 && (
              <li className="px-4 py-6 text-center text-sm text-muted-foreground">
                No categories yet.
              </li>
            )}
          </ul>
        </CardContent>
      </Card>
    </div>
  );
}

function ParentSelect({
  id,
  tree,
  value,
  exclude,
  onChange,
}: {
  id: string;
  tree: CategoryNode[];
  value: string;
  exclude: string | null;
  onChange: (value: string) => void;
}) {
  return (
    <NativeSelect id={id} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">Top level</option>
      {parentChoices(tree, exclude).map((n) => (
        <option key={n.id} value={n.id}>
          {`${"\u00a0\u00a0".repeat(n.depth)}${n.name}`}
        </option>
      ))}
    </NativeSelect>
  );
}

function NatureSelect({
  id,
  value,
  onChange,
}: {
  id: string;
  value: PurchaseNature;
  onChange: (value: PurchaseNature) => void;
}) {
  return (
    <NativeSelect
      id={id}
      value={value}
      onChange={(e) => onChange(e.target.value as PurchaseNature)}
    >
      {PURCHASE_NATURES.map((n) => (
        <option key={n} value={n}>
          {NATURE_LABELS[n]}
        </option>
      ))}
    </NativeSelect>
  );
}

function AddCard({
  tree,
  busy,
  onAdd,
}: {
  tree: CategoryNode[];
  busy: boolean;
  onAdd: (name: string, nature: PurchaseNature, parentId: string | null) => Promise<boolean>;
}) {
  const [name, setName] = useState("");
  const [nature, setNature] = useState<PurchaseNature>("consumable");
  const [parent, setParent] = useState("");

  function pickParent(value: string) {
    setParent(value);
    const chosen = flatten(tree).find((n) => n.id === value);
    if (chosen) setNature(chosen.nature);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!name.trim()) return;
    if (await onAdd(name.trim(), nature, parent || null)) setName("");
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Add a category</CardTitle>
      </CardHeader>
      <CardContent>
        <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => void submit(e)}>
          <div className="flex flex-col gap-field">
            <Label htmlFor="category-name">Name</Label>
            <Input
              id="category-name"
              value={name}
              maxLength={80}
              placeholder="Pets"
              onChange={(e) => setName(e.target.value)}
              className="w-48"
            />
          </div>
          <div className="flex w-48 flex-col gap-1">
            <Label htmlFor="category-parent">Under</Label>
            <ParentSelect
              id="category-parent"
              tree={tree}
              value={parent}
              exclude={null}
              onChange={pickParent}
            />
          </div>
          <div className="flex w-36 flex-col gap-1">
            <Label htmlFor="category-nature">Purchase type</Label>
            <NatureSelect id="category-nature" value={nature} onChange={setNature} />
          </div>
          <Button type="submit" variant="outline" disabled={busy || !name.trim()}>
            <Plus aria-hidden />
            Add
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}

function EditRow({
  node,
  tree,
  busy,
  onCancel,
  onSave,
}: {
  node: CategoryNode;
  tree: CategoryNode[];
  busy: boolean;
  onCancel: () => void;
  onSave: (patch: {
    name: string;
    default_purchase_nature: PurchaseNature;
    parent_id: string | null;
  }) => Promise<void>;
}) {
  const [name, setName] = useState(node.name);
  const [nature, setNature] = useState<PurchaseNature>(node.nature);
  const [parent, setParent] = useState(node.parentId ?? "");

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!name.trim()) return;
    void onSave({ name: name.trim(), default_purchase_nature: nature, parent_id: parent || null });
  }

  return (
    <li className="bg-muted/30 px-4 py-2">
      <form className="flex flex-wrap items-end gap-2" onSubmit={submit}>
        <div className="flex flex-col gap-field">
          <Label htmlFor={`edit-name-${node.id}`}>Name</Label>
          <Input
            id={`edit-name-${node.id}`}
            value={name}
            maxLength={80}
            onChange={(e) => setName(e.target.value)}
            className="w-48"
            autoFocus
          />
        </div>
        <div className="flex w-48 flex-col gap-1">
          <Label htmlFor={`edit-parent-${node.id}`}>Under</Label>
          <ParentSelect
            id={`edit-parent-${node.id}`}
            tree={tree}
            value={parent}
            exclude={node.id}
            onChange={setParent}
          />
        </div>
        <div className="flex w-36 flex-col gap-1">
          <Label htmlFor={`edit-nature-${node.id}`}>Purchase type</Label>
          <NatureSelect id={`edit-nature-${node.id}`} value={nature} onChange={setNature} />
        </div>
        <Button type="submit" disabled={busy || !name.trim()}>
          Save
        </Button>
        <Button type="button" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </form>
    </li>
  );
}
