"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { ArrowRight } from "lucide-react";
import { cn } from "cn";

import { Button } from "@/components/ui/button";
import { callApi } from "@/lib/api";
import { detailHref } from "@/lib/invoice-detail";
import { parseInvoicePage } from "@/lib/invoices";
import {
  hasMorePages,
  originFilters,
  pickNext,
  rememberedList,
  reviewListPaths,
} from "@/lib/next-to-fix";
import { safeOrigin, withFrom } from "@/lib/origin";

/**
 * "Next to fix" (S-34.10): shown on an invoice opened from the Invoices list once it no longer
 * needs review. Opens the next one in that list still needing review; Back from it still returns
 * to the list where it was left. When none is left it says so.
 */
export function NextToFix({
  currentId,
  from,
  className,
}: {
  currentId: string;
  from: string | null;
  className?: string;
}) {
  const router = useRouter();
  const [state, setState] = useState<"idle" | "busy" | "none" | "error">("idle");
  const filters = originFilters(from);
  const origin = safeOrigin(from);
  if (!filters || !origin) return null;

  const next = async () => {
    setState("busy");
    const candidates: string[] = [];
    const paths = reviewListPaths(filters);
    for (let i = 0; i < paths.length; i += 1) {
      const result = await callApi<unknown>("GET", paths[i]);
      if (!result.ok) {
        setState("error");
        return;
      }
      const page = parseInvoicePage(result.data);
      candidates.push(
        ...page.items
          .filter((row) => row.kind === "invoice" && row.status === "needs_review")
          .map((row) => row.id),
      );
      if (!hasMorePages(page.total, i + 1)) break;
    }
    const id = pickNext(currentId, rememberedList(window.sessionStorage, origin), candidates);
    if (!id) {
      setState("none");
      return;
    }
    router.push(withFrom(detailHref(id, ""), origin));
  };

  // The Back link beside it goes to the list.
  if (state === "none") {
    return (
      <p role="status" className={cn("text-sm text-muted-foreground", className)}>
        Nothing left to fix.
      </p>
    );
  }
  return (
    <div className={cn("flex items-center gap-2", className)}>
      {state === "error" && (
        <p role="alert" className="text-sm text-destructive">
          Couldn&apos;t find the next one.
        </p>
      )}
      <Button
        size="sm"
        onClick={() => void next()}
        disabled={state === "busy"}
        data-testid="next-to-fix"
      >
        {state === "busy" ? "Finding…" : "Next to fix"}
        <ArrowRight className="size-4" aria-hidden />
      </Button>
    </div>
  );
}
