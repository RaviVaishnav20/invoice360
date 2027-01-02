// Quick ranges for the Overview and Insights (S-35.8): this month, last month, this year, and the
// last 12 months (the pages' own default, an empty range).

export type DateRange = { dateFrom: string; dateTo: string };

export const PRESETS = ["this-month", "last-month", "this-year", "last-12-months"] as const;
export type Preset = (typeof PRESETS)[number];

export const PRESET_LABELS: Record<Preset, string> = {
  "this-month": "This month",
  "last-month": "Last month",
  "this-year": "This year",
  "last-12-months": "Last 12 months",
};

function iso(year: number, month: number, day: number): string {
  const d = new Date(Date.UTC(year, month, day));
  return d.toISOString().slice(0, 10);
}

/** The range a preset stands for on `today` (the user's own calendar day). Whole months and
 * years, so the link stays the same all month. The last 12 months is the empty range: the API's
 * default, which moves with the day. */
export function presetRange(preset: Preset, today: Date = new Date()): DateRange {
  const year = today.getFullYear();
  const month = today.getMonth();
  switch (preset) {
    case "this-month":
      return { dateFrom: iso(year, month, 1), dateTo: iso(year, month + 1, 0) };
    case "last-month":
      return { dateFrom: iso(year, month - 1, 1), dateTo: iso(year, month, 0) };
    case "this-year":
      return { dateFrom: iso(year, 0, 1), dateTo: iso(year, 11, 31) };
    case "last-12-months":
      return { dateFrom: "", dateTo: "" };
  }
}

/** The preset a range is, if any, so its button shows as chosen. */
export function activePreset(range: DateRange, today: Date = new Date()): Preset | null {
  return (
    PRESETS.find((preset) => {
      const r = presetRange(preset, today);
      return r.dateFrom === range.dateFrom && r.dateTo === range.dateTo;
    }) ?? null
  );
}

/** How many filters are on, for the phone's "Filters" button: each value that isn't empty. A
 * date range counts once. */
export function activeCount(values: readonly (string | boolean | null | undefined)[]): number {
  return values.filter((v) => (typeof v === "string" ? v.trim() !== "" : Boolean(v))).length;
}
