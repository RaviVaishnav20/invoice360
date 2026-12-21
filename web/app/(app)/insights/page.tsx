import { Suspense } from "react";
import type { Metadata } from "next";

import { Insights } from "@/components/insights/insights";

export const metadata: Metadata = { title: "Insights · Invoice 360" };

// Dining, merchants and platforms (S-23.1), then trips (S-22.3); tax paid joins later (S-23.2).
export default function InsightsPage() {
  return (
    <Suspense>
      <Insights />
    </Suspense>
  );
}
