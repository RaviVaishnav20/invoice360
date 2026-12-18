"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { FileText } from "lucide-react";

import { StatusChip } from "@/components/upload/status-chip";
import { DocumentPanel } from "@/components/viewer/document-panel";
import { callApi } from "@/lib/api";
import { applyStatusEvent, type StatusEvent } from "@/lib/events";
import { timeAgo } from "@/lib/notifications";
import {
  hasReason,
  parseDocumentList,
  shownReason,
  thumbnailUrl,
  type RecentDocument,
} from "@/lib/upload";
import { useDocumentEvents } from "@/lib/use-document-events";

const RECENT_LIMIT = 20;

/**
 * The newest documents. Loads again whenever `refreshKey` changes (after each upload). Status
 * chips update live from server-sent events; a document not in the list, a dropped connection, or
 * a document that stopped with a reason (e.g. an unclear photo) loads the list again. Clicking one
 * opens it in a side panel, where a stopped document can be fixed (S-6.3).
 */
export function RecentDocuments({ refreshKey }: { refreshKey: number }) {
  const [docs, setDocs] = useState<RecentDocument[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadedAt, setLoadedAt] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);
  const [reloads, setReloads] = useState(0);
  const reload = useCallback(() => setReloads((n) => n + 1), []);

  // The list as last rendered, to tell whether an event's document is in it.
  const docsRef = useRef(docs);
  useEffect(() => {
    docsRef.current = docs;
  });

  const onStatus = useCallback(
    (event: StatusEvent) => {
      const shown = docsRef.current;
      if (shown === null) return; // the first load is still running
      if (!applyStatusEvent(shown, event).known) {
        reload();
        return;
      }
      setDocs((current) => (current ? applyStatusEvent(current, event).docs : current));
      // The event carries only the status: load the list again for the reason it stopped.
      if (hasReason(event.toStatus)) reload();
    },
    [reload],
  );
  useDocumentEvents(onStatus, reload);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", `/documents?limit=${RECENT_LIMIT}`).then((result) => {
      if (!live) return;
      if (result.ok) {
        setDocs(parseDocumentList(result.data));
        setError(null);
        setLoadedAt(Date.now());
      } else {
        setError(result.message);
      }
    });
    return () => {
      live = false;
    };
  }, [refreshKey, reloads]);

  return (
    <section className="flex flex-col gap-3" aria-labelledby="recent-heading">
      <h2 id="recent-heading" className="text-base font-semibold">
        Recent documents
      </h2>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {docs === null ? (
        !error && <div aria-busy="true" className="h-24 animate-pulse rounded-lg bg-muted" />
      ) : docs.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing uploaded yet</p>
      ) : (
        <ul className="flex flex-col divide-y rounded-lg border" aria-label="Recent documents">
          {docs.map((doc) => (
            <DocumentRow key={doc.id} doc={doc} now={loadedAt} onOpen={() => setOpenId(doc.id)} />
          ))}
        </ul>
      )}
      <DocumentPanel
        documentId={openId}
        liveStatus={docs?.find((d) => d.id === openId)?.status}
        onClose={() => setOpenId(null)}
        onChanged={reload}
      />
    </section>
  );
}

function DocumentRow({
  doc,
  now,
  onOpen,
}: {
  doc: RecentDocument;
  now: number;
  onOpen: () => void;
}) {
  const reason = shownReason(doc);
  return (
    <li data-testid="recent-document">
      <button
        type="button"
        onClick={onOpen}
        className="flex w-full items-center gap-3 p-2.5 text-left hover:bg-muted/50 focus-visible:bg-muted/50 focus-visible:outline-none"
      >
        <Thumbnail url={thumbnailUrl(doc)} />
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="truncate text-sm font-medium">{doc.filename}</span>
          <span className="text-xs text-muted-foreground">
            {timeAgo(doc.createdAt, now)}
            {doc.pageCount > 1 && ` · ${doc.pageCount} pages`}
          </span>
          {reason && (
            <span
              data-testid="document-reason"
              className="text-xs text-amber-700 dark:text-amber-300"
            >
              {reason}
            </span>
          )}
        </div>
        <StatusChip status={doc.status} />
      </button>
    </li>
  );
}

/** The image, or a file icon when there is none or it can't be shown (e.g., a corrupt file). */
function Thumbnail({ url }: { url: string | null }) {
  const [failed, setFailed] = useState(false);
  return (
    <div className="flex size-12 shrink-0 items-center justify-center overflow-hidden rounded-md bg-muted">
      {url && !failed ? (
        // A private, authenticated file: next/image would try to optimise it on the server.
        // eslint-disable-next-line @next/next/no-img-element
        <img
          src={url}
          alt=""
          loading="lazy"
          onError={() => setFailed(true)}
          className="size-full object-cover"
        />
      ) : (
        <FileText className="size-5 text-muted-foreground" aria-hidden />
      )}
    </div>
  );
}
