import type { Metadata } from "next";

import { TripsPanel } from "@/components/insights/trips";

export const metadata: Metadata = { title: "Insights · Invoice 360" };

// Trips first (S-22.3); dining, merchants and tax paid join later (S-23.x).
export default function InsightsPage() {
  return (
    <div className="flex flex-col gap-4">
      <h1 className="text-xl font-semibold">Insights</h1>
      <TripsPanel />
    </div>
  );
}
