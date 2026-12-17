"use client";

import { useCallback, useState } from "react";

import { RecentDocuments } from "@/components/upload/recent-documents";
import { UploadPanel } from "@/components/upload/upload-panel";

/** The Upload tab: the drop area, then the recent documents, refreshed after each upload. */
export function UploadScreen() {
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = useCallback(() => setRefreshKey((k) => k + 1), []);
  return (
    <>
      <UploadPanel onUploaded={refresh} />
      <RecentDocuments refreshKey={refreshKey} />
    </>
  );
}
