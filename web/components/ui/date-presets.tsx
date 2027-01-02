"use client";

import { cn } from "cn";

import { Button } from "@/components/ui/button";
import {
  PRESETS,
  PRESET_LABELS,
  activePreset,
  presetRange,
  type DateRange,
} from "@/lib/date-presets";

/** Quick ranges (S-35.8): this month, last month, this year, the last 12 months. The one the
 * range is shows as chosen. */
export function DatePresets({
  range,
  onChange,
  className,
}: {
  range: DateRange;
  onChange: (range: DateRange) => void;
  className?: string;
}) {
  const chosen = activePreset(range);
  return (
    <div
      role="group"
      aria-label="Quick ranges"
      className={cn("inline-flex w-fit max-w-full overflow-x-auto rounded-lg border", className)}
    >
      {PRESETS.map((preset) => (
        <Button
          key={preset}
          type="button"
          variant={chosen === preset ? "default" : "ghost"}
          className="rounded-none px-2"
          aria-pressed={chosen === preset}
          onClick={() => onChange(presetRange(preset))}
        >
          {PRESET_LABELS[preset]}
        </Button>
      ))}
    </div>
  );
}
