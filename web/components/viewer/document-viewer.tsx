"use client";

import { useCallback, useRef, useState, type ReactNode } from "react";
import {
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  FileWarning,
  RotateCcw,
  RotateCw,
  ZoomIn,
  ZoomOut,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { PDF_FAILED, PDF_LOCKED, PdfPage, type PdfFailure } from "@/components/viewer/pdf-page";
import {
  INITIAL_VIEW,
  MAX_ZOOM,
  MIN_ZOOM,
  clampPage,
  rotateRight,
  viewTransform,
  zoomIn,
  zoomLabel,
  zoomOut,
  type View,
  type ViewSource,
} from "@/lib/viewer";

/**
 * Shows a document: images (one per page) or a PDF (page by page, with pdf.js). The page can be
 * zoomed, rotated and dragged around. Reusable anywhere a document is shown (S-3.3, S-8.2).
 */
export function DocumentViewer({
  source: given,
  openUrl,
  jumpTo = null,
}: {
  source: ViewSource;
  /** The file, to open in a new tab when the preview isn't enough. */
  openUrl: string | null;
  /** Show this page; a new `at` shows it again after the user paged away (S-25.3). */
  jumpTo?: { page: number; at: number } | null;
}) {
  const [page, setPage] = useState(jumpTo?.page ?? 1);
  const [jumped, setJumped] = useState(jumpTo?.at ?? null);
  const [pdfPages, setPdfPages] = useState(0);
  const [pdfFailure, setPdfFailure] = useState<PdfFailure | null>(null);
  const [view, setView] = useState<View>(INITIAL_VIEW);
  // A PDF pdf.js can't open (a protected statement stays encrypted on disk) or can't draw (a scan
  // in a format it can't decode) shows the page images the pipeline rendered from it, when there
  // are any (S-24.3, S-36.10).
  const source: ViewSource =
    given.kind === "pdf" && pdfFailure && given.pageUrls.length > 0
      ? { kind: "images", urls: given.pageUrls }
      : given;
  const pageCount = source.kind === "images" ? source.urls.length : pdfPages;

  const goTo = (n: number) => {
    setPage(clampPage(n, pageCount));
    setView((v) => ({ ...v, x: 0, y: 0 }));
  };

  // A new page asked for from outside: shown at once, while rendering (no effect needed).
  if (jumpTo && jumpTo.at !== jumped) {
    setJumped(jumpTo.at);
    setPage(pageCount > 0 ? clampPage(jumpTo.page, pageCount) : Math.max(1, jumpTo.page));
    setView((v) => ({ ...v, x: 0, y: 0 }));
  }

  if (source.kind === "table") {
    return (
      <Unavailable
        openUrl={openUrl}
        message="This statement came from a spreadsheet, so there's no page to show. Open the file to see it."
      />
    );
  }
  if (source.kind === "none") {
    return (
      <Unavailable openUrl={openUrl} message="There's nothing to preview for this document." />
    );
  }
  if (source.kind === "pdf" && pdfFailure) {
    // Nothing to page through or zoom: no toolbar.
    return (
      <Unavailable openUrl={openUrl} message={pdfFailure === "locked" ? PDF_LOCKED : PDF_FAILED} />
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="document-viewer">
      <div className="flex flex-wrap items-center gap-1 border-b px-4 py-2">
        <Button
          variant="ghost"
          size="icon"
          aria-label="Previous page"
          disabled={page <= 1}
          onClick={() => goTo(page - 1)}
        >
          <ChevronLeft />
        </Button>
        <span className="min-w-20 text-center text-sm tabular-nums" data-testid="page-indicator">
          {pageCount > 0 ? `Page ${page} of ${pageCount}` : "Loading…"}
        </span>
        <Button
          variant="ghost"
          size="icon"
          aria-label="Next page"
          disabled={page >= pageCount}
          onClick={() => goTo(page + 1)}
        >
          <ChevronRight />
        </Button>
        <div className="mx-1 h-4 w-px bg-border" aria-hidden />
        <Button
          variant="ghost"
          size="icon"
          aria-label="Zoom out"
          disabled={view.zoom <= MIN_ZOOM}
          onClick={() => setView((v) => ({ ...v, zoom: zoomOut(v.zoom) }))}
        >
          <ZoomOut />
        </Button>
        <span className="w-12 text-center text-xs tabular-nums text-muted-foreground">
          {zoomLabel(view.zoom)}
        </span>
        <Button
          variant="ghost"
          size="icon"
          aria-label="Zoom in"
          disabled={view.zoom >= MAX_ZOOM}
          onClick={() => setView((v) => ({ ...v, zoom: zoomIn(v.zoom) }))}
        >
          <ZoomIn />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          aria-label="Rotate"
          onClick={() => setView((v) => ({ ...v, rotation: rotateRight(v.rotation) }))}
        >
          <RotateCw />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          aria-label="Reset view"
          onClick={() => setView(INITIAL_VIEW)}
        >
          <RotateCcw />
        </Button>
        {openUrl && (
          <a
            href={openUrl}
            target="_blank"
            rel="noopener"
            className="ml-auto inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
          >
            Open file <ExternalLink className="size-4" aria-hidden />
          </a>
        )}
      </div>
      <Stage view={view} onPan={(x, y) => setView((v) => ({ ...v, x, y }))}>
        {source.kind === "images" ? (
          <PageImage
            key={source.urls[page - 1]}
            url={source.urls[page - 1]}
            page={page}
            openUrl={openUrl}
          />
        ) : (
          <PdfPage
            url={source.url}
            page={page}
            onLoaded={setPdfPages}
            onFailed={setPdfFailure}
            // With page images to fall back on, a page pdf.js can't fully decode shows its image.
            strict={source.pageUrls.length > 0}
            fallback={(message) => <Unavailable openUrl={openUrl} message={message} />}
          />
        )}
      </Stage>
    </div>
  );
}

/** The area the page sits in: drag to move it; zoom and rotation come from `view`. */
function Stage({
  view,
  onPan,
  children,
}: {
  view: View;
  onPan: (x: number, y: number) => void;
  children: ReactNode;
}) {
  const drag = useRef<{ startX: number; startY: number; x: number; y: number } | null>(null);
  const [dragging, setDragging] = useState(false);

  const onPointerDown = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      if (e.button !== 0 || (e.target as HTMLElement).closest("a, button")) return;
      e.currentTarget.setPointerCapture(e.pointerId);
      drag.current = { startX: e.clientX, startY: e.clientY, x: view.x, y: view.y };
      setDragging(true);
    },
    [view.x, view.y],
  );
  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (d) onPan(d.x + e.clientX - d.startX, d.y + e.clientY - d.startY);
  };
  const stop = () => {
    drag.current = null;
    setDragging(false);
  };

  return (
    <div
      data-testid="viewer-stage"
      className={`relative min-h-0 flex-1 touch-none overflow-hidden bg-muted/40 select-none ${dragging ? "cursor-grabbing" : "cursor-grab"}`}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={stop}
      onPointerCancel={stop}
    >
      <div
        data-testid="viewer-page"
        className="flex size-full items-center justify-center p-4"
        style={{
          transform: viewTransform(view),
          transition: dragging ? "none" : "transform 120ms",
        }}
      >
        {children}
      </div>
    </div>
  );
}

function PageImage({ url, page, openUrl }: { url: string; page: number; openUrl: string | null }) {
  const [failed, setFailed] = useState(false);
  if (failed) {
    return <Unavailable openUrl={openUrl} message="This browser can't show this image." />;
  }
  return (
    // A private, authenticated file: next/image would try to optimise it on the server.
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={url}
      alt={`Page ${page}`}
      draggable={false}
      onError={() => setFailed(true)}
      className="max-h-full max-w-full bg-white object-contain shadow-sm"
    />
  );
}

function Unavailable({ message, openUrl }: { message: string; openUrl: string | null }) {
  return (
    <div className="flex flex-col items-center gap-2 p-8 text-center text-sm text-muted-foreground">
      <FileWarning className="size-8" aria-hidden />
      <p>{message}</p>
      {openUrl && (
        <a
          href={openUrl}
          target="_blank"
          rel="noopener"
          className="text-primary underline-offset-4 hover:underline"
        >
          Open file
        </a>
      )}
    </div>
  );
}
