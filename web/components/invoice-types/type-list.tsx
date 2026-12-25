"use client";

import { useEffect, useState } from "react";

import { useRestoreOnReturn } from "@/components/shell/return-place";
import { FromLink } from "@/components/shell/back-link";
import { formatWhen } from "@/lib/admin";
import { callApi } from "@/lib/api";
import {
  activeVersionLabel,
  formatPct,
  originLabel,
  parseTypes,
  type TypeRow,
} from "@/lib/invoice-types";

/** The Invoice types tab (S-10.3): every registry type, its active version and how it is doing. */
export function TypeList() {
  const [types, setTypes] = useState<TypeRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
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
              <th className="px-3 py-2 font-medium">Type</th>
              <th className="px-3 py-2 font-medium">Family</th>
              <th className="px-3 py-2 font-medium">Origin</th>
              <th className="px-3 py-2 font-medium">Status</th>
              <th className="px-3 py-2 text-right font-medium">Active</th>
              <th className="px-3 py-2 text-right font-medium">Documents</th>
              <th className="px-3 py-2 text-right font-medium">Needs review</th>
              <th className="px-3 py-2 font-medium">Last used</th>
            </tr>
          </thead>
          <tbody>
            {types?.map((t) => (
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
