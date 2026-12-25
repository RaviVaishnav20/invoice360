"use client";

import { useState, type ReactNode } from "react";
import { FileText } from "lucide-react";

import { SourceEmailLines } from "@/components/upload/source-email-lines";
import { StatusChip } from "@/components/upload/status-chip";
import { timeAgo } from "@/lib/notifications";
import { shownReason, thumbnailUrl, type RecentDocument } from "@/lib/upload";

/**
 * One document: thumbnail, name, when, why it stopped (if it did) and its status. Clicking it
 * opens the document panel. `note` is a neutral line under the name (e.g. "Merged into …");
 * `action` a button shown after the row (e.g. "Split"); `footer` more under the row, outside its
 * button (e.g. the links to the parts of a split document).
 */
export function DocumentRow({
  doc,
  now,
  onOpen,
  note,
  action,
  footer,
}: {
  doc: RecentDocument;
  now: number;
  onOpen: () => void;
  note?: string | null;
  action?: ReactNode;
  footer?: ReactNode;
}) {
  const reason = shownReason(doc);
  return (
    <li data-testid="batch-document" className="flex flex-col">
      <div className="flex items-center">
        <button
          type="button"
          onClick={onOpen}
          className="flex min-w-0 flex-1 items-center gap-3 p-2.5 text-left hover:bg-muted/50 focus-visible:bg-muted/50 focus-visible:outline-none"
        >
          <Thumbnail url={thumbnailUrl(doc)} />
          <div className="flex min-w-0 flex-1 flex-col gap-0.5">
            <span className="truncate text-sm font-medium">{doc.filename}</span>
            <span className="text-xs text-muted-foreground">
              {timeAgo(doc.createdAt, now)}
              {doc.pageCount > 1 && ` · ${doc.pageCount} pages`}
            </span>
            {doc.sourceEmail && (
              <SourceEmailLines email={doc.sourceEmail} gmailAccount={doc.gmailAccount ?? null} />
            )}
            {reason && (
              <span
                data-testid="document-reason"
                className="text-xs text-amber-700 dark:text-amber-300"
              >
                {reason}
              </span>
            )}
            {note && (
              <span data-testid="document-note" className="text-xs text-muted-foreground">
                {note}
              </span>
            )}
          </div>
          <StatusChip status={doc.status} />
        </button>
        {action && <div className="shrink-0 pr-2.5">{action}</div>}
      </div>
      {/* Lined up with the name: past the thumbnail (3rem), its gap (0.75rem) and padding. */}
      {footer && <div className="pb-2.5 pl-[4.375rem] pr-2.5">{footer}</div>}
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
