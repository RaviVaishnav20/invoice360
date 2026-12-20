"use client";

import { useCallback, useState } from "react";

import { BatchList } from "@/components/upload/batch-list";
import { UploadPanel } from "@/components/upload/upload-panel";

/** The Upload tab: the drop area, then the batches, refreshed after each upload. */
export function UploadScreen() {
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = useCallback(() => setRefreshKey((k) => k + 1), []);
  return (
    <>
      <UploadPanel onUploaded={refresh} />
      <BatchList refreshKey={refreshKey} />
    </>
  );
}
