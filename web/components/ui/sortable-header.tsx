import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import { cn } from "cn";

import { ariaSort, type SortState } from "@/lib/sort";

/**
 * A column header that sorts its table (S-34.13). An arrow shows the column and direction; the
 * header itself is a button, and `aria-sort` tells screen readers the order.
 */
export function SortableHeader<K extends string>({
  label,
  sortKey,
  state,
  onSort,
  numeric = false,
  className,
}: {
  label: string;
  sortKey: K;
  state: SortState<K>;
  onSort: (key: K) => void;
  /** Right-aligned, for amounts and counts. */
  numeric?: boolean;
  className?: string;
}) {
  const sort = ariaSort(state, sortKey);
  const Arrow = sort === "ascending" ? ArrowUp : sort === "descending" ? ArrowDown : ArrowUpDown;
  return (
    <th scope="col" aria-sort={sort} className={cn(numeric && "text-right", className)}>
      <button
        type="button"
        onClick={() => onSort(sortKey)}
        data-testid={`sort-${sortKey}`}
        className={cn(
          // Middle, not baseline: reversed, a button's baseline would be the arrow's, and a
          // right-aligned head would sit higher than the rest (S-35.8).
          "group inline-flex items-center gap-1 rounded-sm align-middle whitespace-nowrap hover:underline focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none",
          numeric && "flex-row-reverse",
        )}
      >
        {label}
        <Arrow
          className={cn(
            "size-4 shrink-0",
            sort === "none" && "opacity-0 group-hover:opacity-40 group-focus-visible:opacity-40",
          )}
          aria-hidden
        />
      </button>
    </th>
  );
}
