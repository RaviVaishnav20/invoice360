"use client";

import type { ReactNode } from "react";
import { X } from "lucide-react";

import { behindLabel } from "@/lib/behind";
import { exclusionSummary, type Exclusions } from "@/lib/exclusions";

/**
 * The Overview row a list was opened from (S-34.9): "Merchant: Unknown ✕". Clearing it shows the
 * whole list again, without the exclusions the Overview row brought along (listed next to it).
 */
export function BehindChip({
  selector,
  name,
  exclusions,
  onClear,
  children,
}: {
  selector: string;
  name: string | null;
  exclusions: Exclusions;
  onClear: () => void;
  /** More to say next to it, such as a link to the row's bank and card rows. */
  children?: ReactNode;
}) {
  const label = behindLabel(selector, name);
  const leftOut = exclusionSummary(exclusions);
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-sm" data-testid="behind">
      <span
        className="inline-flex items-center gap-1 rounded-full bg-primary/10 py-0.5 pr-1 pl-2.5 text-xs font-medium text-primary"
        data-testid="behind-chip"
      >
        {label}
        <button
          type="button"
          onClick={onClear}
          className="flex size-5 items-center justify-center rounded-full hover:bg-primary/15"
          aria-label={`Clear ${label}`}
        >
          <X className="size-3.5" aria-hidden />
        </button>
      </span>
      {leftOut.length > 0 && (
        <span className="text-xs text-muted-foreground">
          As on the Overview: {leftOut.join(", ").toLowerCase()}
        </span>
      )}
      {children}
    </div>
  );
}
