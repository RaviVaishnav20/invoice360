"use client";

import { useEffect, useState } from "react";
import { FileText } from "lucide-react";
import { cn } from "cn";

import { callApi } from "@/lib/api";
import { timeAgo } from "@/lib/notifications";
import {
  parseDocumentList,
  statusChip,
  thumbnailUrl,
  type ChipTone,
  type RecentDocument,
} from "@/lib/upload";

const RECENT_LIMIT = 20;

const TONES: Record<ChipTone, string> = {
  neutral: "bg-muted text-muted-foreground",
  info: "bg-blue-100 text-blue-800 dark:bg-blue-950 dark:text-blue-200",
  ok: "bg-green-100 text-green-800 dark:bg-green-950 dark:text-green-200",
  warn: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200",
  error: "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-200",
};

/** The newest documents. Loads again whenever `refreshKey` changes (after each upload). */
export function RecentDocuments({ refreshKey }: { refreshKey: number }) {
  const [docs, setDocs] = useState<RecentDocument[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadedAt, setLoadedAt] = useState(0);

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
  }, [refreshKey]);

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
            <DocumentRow key={doc.id} doc={doc} now={loadedAt} />
          ))}
        </ul>
      )}
    </section>
  );
}

function DocumentRow({ doc, now }: { doc: RecentDocument; now: number }) {
  const chip = statusChip(doc.status);
  return (
    <li data-testid="recent-document" className="flex items-center gap-3 p-2.5">
      <Thumbnail url={thumbnailUrl(doc)} />
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="truncate text-sm font-medium">{doc.filename}</span>
        <span className="text-xs text-muted-foreground">
          {timeAgo(doc.createdAt, now)}
          {doc.pageCount > 1 && ` · ${doc.pageCount} pages`}
        </span>
      </div>
      <span
        data-testid="status-chip"
        className={cn("shrink-0 rounded-full px-2 py-0.5 text-xs font-medium", TONES[chip.tone])}
      >
        {chip.label}
      </span>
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
