import { Suspense } from "react";
import type { Metadata } from "next";

import { TripDetail } from "@/components/insights/trip-detail";

export const metadata: Metadata = { title: "Trip · Invoice 360" };

// The trip id is read from the URL inside the boundary (`useParams`), so the page shell stays
// instant.
export default function TripPage() {
  return (
    <Suspense>
      <TripDetail />
    </Suspense>
  );
}
