"use client";

import { useEffect, useState } from "react";

import { useRestoreOnReturn } from "@/components/shell/return-place";
import { FromLink } from "@/components/shell/back-link";
import { SortableHeader } from "@/components/ui/sortable-header";
import { formatWhen } from "@/lib/admin";
import { callApi } from "@/lib/api";
import {
  activeVersionLabel,
  formatPct,
  originLabel,
  parseTypes,
  type TypeRow,
} from "@/lib/invoice-types";
import { sortRows, type SortColumn } from "@/lib/sort";
import { useUrlSort } from "@/lib/use-url-sort";

const SORT_KEYS = [
  "type",
  "family",
  "origin",
  "status",
  "active",
  "documents",
  "review",
  "used",
] as const;
type SortKey = (typeof SORT_KEYS)[number];

const SORT: Record<SortKey, SortColumn<TypeRow>> = {
  type: { kind: "text", value: (t) => t.displayName },
  family: { kind: "text", value: (t) => t.family },
  origin: { kind: "text", value: (t) => originLabel(t.origin) },
  status: { kind: "text", value: (t) => t.status },
  active: { kind: "number", value: (t) => t.activeVersion },
  documents: { kind: "number", value: (t) => t.documentsProcessed },
  review: { kind: "number", value: (t) => t.needsReviewPct },
  used: { kind: "date", value: (t) => t.lastUsedAt },
};

const COLUMNS: { key: SortKey; label: string; numeric?: boolean }[] = [
  { key: "type", label: "Type" },
  { key: "family", label: "Family" },
  { key: "origin", label: "Origin" },
  { key: "status", label: "Status" },
  { key: "active", label: "Active", numeric: true },
  { key: "documents", label: "Documents", numeric: true },
  { key: "review", label: "Needs review", numeric: true },
  { key: "used", label: "Last used" },
];

/** The Invoice types tab (S-10.3): every registry type, its active version and how it is doing. */
export function TypeList() {
  const [types, setTypes] = useState<TypeRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sort, sortBy] = useUrlSort(SORT_KEYS);
  // Coming back from a detail page opens the list where it was left (S-34.10).
  useRestoreOnReturn(types !== null || error !== null);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", "/admin/types").then((result) => {
      if (!live) return;
      if (result.ok) setTypes(parseTypes(result.data));
      else setError(result.message);
    });
    return () => {
      live = false;
    };
  }, []);

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-xl font-semibold">Invoice types</h1>
        <p className="text-sm text-muted-foreground">
          How each kind of document is read. Needs review is the share of the last 30 days&apos;
          documents that failed the checks.
        </p>
      </div>

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      <div className="overflow-x-auto rounded-xl border">
        <table className="w-full text-sm" aria-busy={types === null}>
          <thead className="bg-muted/50 text-left">
            <tr>
              {COLUMNS.map((col) => (
                <SortableHeader
                  key={col.key}
                  label={col.label}
                  sortKey={col.key}
                  state={sort}
                  onSort={sortBy}
                  numeric={col.numeric}
                  className="px-3 py-2 font-medium"
                />
              ))}
            </tr>
          </thead>
          <tbody>
            {(types ? sortRows(types, SORT, sort) : []).map((t) => (
              <tr key={t.key} data-testid="type-row" className="border-t">
                <td className="px-3 py-2">
                  <FromLink
                    href={`/invoice-types/${encodeURIComponent(t.key)}`}
                    className="font-medium underline-offset-4 hover:underline"
                  >
                    {t.displayName}
                  </FromLink>
                  <div className="font-mono text-xs text-muted-foreground">{t.key}</div>
                </td>
                <td className="px-3 py-2 capitalize">{t.family}</td>
                <td className="px-3 py-2">{originLabel(t.origin)}</td>
                <td className="px-3 py-2 capitalize">{t.status}</td>
                <td className="px-3 py-2 text-right tabular-nums">{activeVersionLabel(t)}</td>
                <td className="px-3 py-2 text-right tabular-nums">{t.documentsProcessed}</td>
                <td className="px-3 py-2 text-right tabular-nums">{formatPct(t.needsReviewPct)}</td>
                <td className="px-3 py-2 whitespace-nowrap">
                  {t.lastUsedAt ? formatWhen(t.lastUsedAt) : "Never"}
                </td>
              </tr>
            ))}
            {types?.length === 0 && (
              <tr>
                <td colSpan={8} className="px-3 py-6 text-center text-muted-foreground">
                  No types yet. Run make seed-types.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
