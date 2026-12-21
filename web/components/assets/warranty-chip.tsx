import { cn } from "cn";

import { CHIP_TONES } from "@/components/upload/status-chip";
import { assetChip, type AssetRow } from "@/lib/assets";

/** An item's warranty status, or "Sold" / "Disposed", as a small coloured chip. */
export function WarrantyChip({ row }: { row: Pick<AssetRow, "status" | "warrantyStatus"> }) {
  const chip = assetChip(row);
  return (
    <span
      data-testid="warranty-chip"
      className={cn(
        "shrink-0 rounded-full px-2 py-0.5 text-xs font-medium whitespace-nowrap",
        CHIP_TONES[chip.tone],
      )}
    >
      {chip.label}
    </span>
  );
}
