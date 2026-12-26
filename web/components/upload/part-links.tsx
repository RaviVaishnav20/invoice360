"use client";

import { Button } from "@/components/ui/button";
import { partName, type SplitPart } from "@/lib/splits";

/** One button per part of a split document (S-34.11), or per receipt cropped from it (S-34.12),
 * each opening that part. */
export function PartLinks({
  parts,
  onOpen,
}: {
  parts: readonly SplitPart[];
  onOpen: (id: string) => void;
}) {
  if (parts.length === 0) return null;
  return (
    <ul className="flex flex-wrap gap-1.5" aria-label="Parts">
      {parts.map((part, i) => {
        const pages = partName(parts, i);
        return (
          <li key={part.id}>
            <Button
              type="button"
              size="sm"
              variant="outline"
              data-testid="split-part"
              aria-label={`Open part ${i + 1}, ${pages}`}
              onClick={() => onOpen(part.id)}
            >
              {pages.charAt(0).toUpperCase() + pages.slice(1)}
            </Button>
          </li>
        );
      })}
    </ul>
  );
}
