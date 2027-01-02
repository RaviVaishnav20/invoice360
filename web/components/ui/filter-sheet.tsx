"use client";

import type { ReactNode } from "react";
import { SlidersHorizontal } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Sheet, SheetClose, SheetContent, SheetTitle, SheetTrigger } from "@/components/ui/sheet";

/**
 * A list's filter fields (S-35.8): in line from the `sm` width up, and on a phone behind one
 * "Filters" button that says how many are on. The fields are drawn by `children`, called with an
 * id prefix ("" in line, "sheet-" in the panel) so their labels point at the right field while
 * both are in the page.
 */
export function FilterFields({
  count,
  children,
}: {
  count: number;
  children: (idPrefix: string) => ReactNode;
}) {
  return (
    <>
      <div className="hidden sm:contents">{children("")}</div>
      <div className="sm:hidden">
        <Sheet>
          <FiltersButton count={count} />
          <SheetContent aria-describedby={undefined}>
            <div className="border-b p-4 pr-12">
              <SheetTitle>Filters</SheetTitle>
            </div>
            <div className="grid flex-1 content-start grid-cols-2 gap-4 overflow-y-auto p-4">
              {children("sheet-")}
            </div>
            <div className="border-t p-4">
              <SheetClose render={<Button type="button" className="w-full" />}>Done</SheetClose>
            </div>
          </SheetContent>
        </Sheet>
      </div>
    </>
  );
}

/** The button that opens a filter panel, with how many filters are on. Inside a `Sheet`. */
export function FiltersButton({ count, className }: { count: number; className?: string }) {
  return (
    <SheetTrigger
      render={<Button type="button" variant="outline" className={className} />}
      data-testid="filters-button"
    >
      <SlidersHorizontal className="size-4" aria-hidden />
      Filters
      {count > 0 && (
        <span
          className="rounded-full bg-primary px-2 label-text text-primary-foreground tabular-nums"
          aria-label={`${count} on`}
          data-testid="filters-count"
        >
          {count}
        </span>
      )}
    </SheetTrigger>
  );
}
