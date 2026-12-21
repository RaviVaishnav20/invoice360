import { Suspense } from "react";
import type { Metadata } from "next";

import { AssetDetail } from "@/components/assets/asset-detail";

export const metadata: Metadata = { title: "Asset · Invoice 360" };

// The asset id is read from the URL inside the boundary (`useParams`), so the page shell stays
// instant.
export default function AssetPage() {
  return (
    <Suspense>
      <AssetDetail />
    </Suspense>
  );
}
