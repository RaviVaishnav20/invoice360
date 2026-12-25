"use client";

import { Suspense, useCallback, useState } from "react";
import { useSearchParams } from "next/navigation";

import { BatchList } from "@/components/upload/batch-list";
import { UploadPanel } from "@/components/upload/upload-panel";
import { shareNotice } from "@/lib/share";

/** The Upload tab: the drop area, then the batches, refreshed after each upload. Files shared
 * into the app (S-16.4) land here with a short note of what was added. */
export function UploadScreen() {
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = useCallback(() => setRefreshKey((k) => k + 1), []);
  return (
    <>
      <Suspense fallback={null}>
        <SharedNotice />
      </Suspense>
      <UploadPanel onUploaded={refresh} />
      {/* The open document panel is kept in the URL (S-34.10). */}
      <Suspense fallback={null}>
        <BatchList refreshKey={refreshKey} />
      </Suspense>
    </>
  );
}

function SharedNotice() {
  const notice = shareNotice(useSearchParams());
  if (!notice) return null;
  const error = notice.tone === "error";
  return (
    <p
      role={error ? "alert" : "status"}
      className={
        error
          ? "rounded-lg border border-destructive/40 px-3 py-2 text-sm text-destructive"
          : "rounded-lg border px-3 py-2 text-sm"
      }
    >
      {notice.text}
    </p>
  );
}
