import { cn } from "cn";

import { statusChip, type ChipTone } from "@/lib/upload";

/** Background and text colours for each chip tone. */
export const CHIP_TONES: Record<ChipTone, string> = {
  neutral: "bg-muted text-muted-foreground",
  info: "bg-blue-100 text-blue-800 dark:bg-blue-950 dark:text-blue-200",
  ok: "bg-green-100 text-green-800 dark:bg-green-950 dark:text-green-200",
  warn: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200",
  error: "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-200",
};

/** A document's status as a small coloured chip. */
export function StatusChip({ status }: { status: string }) {
  const chip = statusChip(status);
  return (
    <span
      data-testid="status-chip"
      className={cn("shrink-0 rounded-full px-2 py-0.5 text-xs font-medium", CHIP_TONES[chip.tone])}
    >
      {chip.label}
    </span>
  );
}
