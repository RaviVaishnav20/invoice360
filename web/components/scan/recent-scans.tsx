"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { DocumentRow } from "@/components/upload/document-row";
import { useDocParam } from "@/components/shell/return-place";
import { DocumentPanel } from "@/components/viewer/document-panel";
import { callApi } from "@/lib/api";
import { SCAN_DOC_PARAM, type ScanLink } from "@/lib/capture";
import { applyStatusEvent, type StatusEvent } from "@/lib/events";
import { hasReason, parseDocumentList, type RecentDocument } from "@/lib/upload";
import { useDocumentEvents } from "@/lib/use-document-events";

export const RECENT_SCANS = 10;

/** A notification's "Retake page N" belongs to its document only. */
const SCAN_DROP = ["retake"];

/**
 * The user's latest documents, newest first, with live statuses. A document opens in the side
 * panel, where a stopped one can be fixed (S-6.3). Loads again when `refreshKey` changes.
 * `initialOpen` opens a document straight away, with its "Retake page N" ready (S-16.3).
 * Closing the panel drops the link's `document` and `retake` from the URL.
 */
export function RecentScans({
  refreshKey,
  initialOpen = null,
}: {
  refreshKey: number;
  initialOpen?: ScanLink | null;
}) {
  const [docs, setDocs] = useState<RecentDocument[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadedAt, setLoadedAt] = useState(0);
  const [reloads, setReloads] = useState(0);
  // The open panel lives in the URL, in the same `document` a notification's link uses, so coming
  // back from a statement reopens it (S-34.10).
  const [openId, setOpenId] = useDocParam(SCAN_DOC_PARAM, SCAN_DROP);
  const reload = useCallback(() => setReloads((n) => n + 1), []);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", `/documents?limit=${RECENT_SCANS}`).then((result) => {
      if (!live) return;
      if (!result.ok) {
        setError(result.message);
        return;
      }
      setError(null);
      setDocs(parseDocumentList(result.data));
      setLoadedAt(Date.now());
    });
    return () => {
      live = false;
    };
  }, [refreshKey, reloads]);

  // The list as last rendered, for the event handler.
  const docsRef = useRef(docs);
  useEffect(() => {
    docsRef.current = docs;
  });

  const onStatus = useCallback(
    (event: StatusEvent) => {
      const current = docsRef.current;
      if (!current) return;
      const { docs: next, known } = applyStatusEvent(current, event);
      if (known) setDocs(next);
      // A new document, or a stop whose reason isn't loaded yet: load the list again.
      if (!known || hasReason(event.toStatus)) reload();
    },
    [reload],
  );
  useDocumentEvents(onStatus, reload);

  const open = docs?.find((d) => d.id === openId);

  return (
    <section aria-labelledby="recent-scans" className="flex flex-col gap-2">
      <h2 id="recent-scans" className="section-title">
        Recent scans
      </h2>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {docs === null && !error && <p className="text-sm text-muted-foreground">Loading…</p>}
      {docs?.length === 0 && (
        <p className="text-sm text-muted-foreground">Nothing yet. Scan your first bill.</p>
      )}
      {docs && docs.length > 0 && (
        <ul data-testid="recent-scans" className="divide-y rounded-xl border surface-card">
          {docs.map((doc) => (
            <DocumentRow key={doc.id} doc={doc} now={loadedAt} onOpen={() => setOpenId(doc.id)} />
          ))}
        </ul>
      )}
      <DocumentPanel
        documentId={openId}
        liveStatus={open?.status}
        retakePage={openId === initialOpen?.documentId ? initialOpen.retakePage : null}
        onClose={() => setOpenId(null)}
        onChanged={reload}
        onOpenDocument={setOpenId}
      />
    </section>
  );
}
