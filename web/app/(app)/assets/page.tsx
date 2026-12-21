import { Suspense } from "react";
import type { Metadata } from "next";

import { AssetList } from "@/components/assets/asset-list";

export const metadata: Metadata = { title: "Assets · Invoice 360" };

export default function AssetsPage() {
  return (
    <Suspense>
      <AssetList />
    </Suspense>
  );
}
