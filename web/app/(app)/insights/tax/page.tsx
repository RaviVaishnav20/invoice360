import { Suspense } from "react";
import type { Metadata } from "next";

import { TaxPage } from "@/components/insights/tax-page";

export const metadata: Metadata = { title: "Tax paid · Invoice 360" };

// Tax paid month by month, with the CSV (S-23.2); Insights links here from its summary (S-34.17).
export default function InsightsTaxPage() {
  return (
    <Suspense>
      <TaxPage />
    </Suspense>
  );
}
