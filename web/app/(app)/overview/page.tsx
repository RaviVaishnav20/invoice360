import { Suspense } from "react";
import type { Metadata } from "next";

import { Overview } from "@/components/overview/overview";

export const metadata: Metadata = { title: "Overview · Invoice 360" };

export default function OverviewPage() {
  return (
    <Suspense>
      <Overview />
    </Suspense>
  );
}
