import { Suspense } from "react";
import type { Metadata } from "next";

import { TravelPage } from "@/components/travel/travel-page";

export const metadata: Metadata = { title: "Travel · Invoice 360" };

// Every flight the user has taken (S-34.20). The list's sort is kept in the URL.
export default function TravelRoute() {
  return (
    <Suspense>
      <TravelPage />
    </Suspense>
  );
}
