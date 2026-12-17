"use client";

import { useEffect, useState } from "react";

import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { StatusChip } from "@/components/upload/status-chip";
import { DocumentViewer } from "@/components/viewer/document-viewer";
import { callApi } from "@/lib/api";
import { openUrl, parseDocumentDetail, viewSource, type ViewerDocument } from "@/lib/viewer";

type Loaded = { id: string; doc: ViewerDocument | null; error: string | null };

/**
 * A side panel showing the document `documentId`; closed when it is null. `liveStatus`, when
 * given, is the document's latest status, newer than the one loaded with it.
 */
export function DocumentPanel({
  documentId,
  liveStatus,
  onClose,
}: {
  documentId: string | null;
  liveStatus?: string;
  onClose: () => void;
}) {
  const [loaded, setLoaded] = useState<Loaded | null>(null);

  useEffect(() => {
    if (!documentId) return;
    let live = true;
    void callApi<unknown>("GET", `/documents/${encodeURIComponent(documentId)}`).then((result) => {
      if (!live) return;
      if (!result.ok) {
        setLoaded({ id: documentId, doc: null, error: result.message });
        return;
      }
      const doc = parseDocumentDetail(result.data);
      setLoaded({ id: documentId, doc, error: doc ? null : "Couldn't open this document." });
    });
    return () => {
      live = false;
    };
  }, [documentId]);

  // Until the new document arrives, don't show the one opened before.
  const current = loaded?.id === documentId ? loaded : null;

  return (
    <Sheet open={documentId !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent data-testid="document-panel">
        <div className="flex items-center gap-2 border-b py-3 pr-12 pl-4">
          <SheetTitle className="min-w-0 truncate">
            {current?.doc?.filename ?? "Document"}
          </SheetTitle>
          {current?.doc && <StatusChip status={liveStatus ?? current.doc.status} />}
        </div>
        <SheetDescription className="sr-only">Preview of the uploaded file</SheetDescription>
        {current?.error ? (
          <p role="alert" className="p-4 text-sm text-destructive">
            {current.error}
          </p>
        ) : current?.doc ? (
          <DocumentViewer
            key={current.doc.id}
            source={viewSource(current.doc)}
            openUrl={openUrl(current.doc)}
          />
        ) : (
          <div aria-busy="true" className="m-4 flex-1 animate-pulse rounded-lg bg-muted" />
        )}
      </SheetContent>
    </Sheet>
  );
}
