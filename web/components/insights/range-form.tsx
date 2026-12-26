"use client";

import { usePathname, useRouter } from "next/navigation";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { DEFAULT_INSIGHTS_RANGE, insightsRangeToParams, type InsightsRange } from "@/lib/insights";

/** The Insights date range, kept in the URL: From, To, and back to the last 12 months. `shown`
 * is the range the API answered with, filled in while the URL has none. */
export function InsightsRangeForm({
  range,
  shown,
  idPrefix = "insights",
}: {
  range: InsightsRange;
  shown: InsightsRange | null;
  idPrefix?: string;
}) {
  const router = useRouter();
  const pathname = usePathname();
  const go = (next: InsightsRange) => {
    const query = insightsRangeToParams(next).toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  };
  const isFiltered = Boolean(range.dateFrom || range.dateTo);
  return (
    <form
      className="flex flex-wrap items-center gap-x-3 gap-y-2"
      onSubmit={(e) => e.preventDefault()}
      aria-label="Date range"
    >
      <div className="flex items-center gap-2">
        <Label htmlFor={`${idPrefix}-from`} className="text-muted-foreground">
          From
        </Label>
        <Input
          id={`${idPrefix}-from`}
          type="date"
          className="h-8 w-38"
          value={range.dateFrom || shown?.dateFrom || ""}
          onChange={(e) => go({ ...range, dateFrom: e.target.value })}
        />
      </div>
      <div className="flex items-center gap-2">
        <Label htmlFor={`${idPrefix}-to`} className="text-muted-foreground">
          To
        </Label>
        <Input
          id={`${idPrefix}-to`}
          type="date"
          className="h-8 w-38"
          value={range.dateTo || shown?.dateTo || ""}
          onChange={(e) => go({ ...range, dateTo: e.target.value })}
        />
      </div>
      {isFiltered && (
        <Button type="button" variant="ghost" size="sm" onClick={() => go(DEFAULT_INSIGHTS_RANGE)}>
          Last 12 months
        </Button>
      )}
    </form>
  );
}
