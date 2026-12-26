import { Suspense } from "react";
import type { Metadata } from "next";

import { Insights } from "@/components/insights/insights";

export const metadata: Metadata = { title: "Insights · Invoice 360" };

// What changed and why, on one screen (S-34.17): headline changes, change by category, a
// weekday heatmap, dining, platforms, tax paid in short and trips.
export default function InsightsPage() {
  return (
    <Suspense>
      <Insights />
    </Suspense>
  );
}
