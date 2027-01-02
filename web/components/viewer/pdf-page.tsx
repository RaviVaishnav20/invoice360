"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import type { PDFDocumentProxy, RenderTask } from "pdfjs-dist";

import { pdfAssetOptions } from "@/lib/viewer";

/** Draw at this many times the fitted size, so zooming in stays sharp. */
const OVERSAMPLE = 2;
/** Browsers refuse very large canvases; stay well under their limits. */
const MAX_CANVAS_PIXELS = 16_000_000;

export const PDF_LOCKED = "This PDF is password protected, so it can't be previewed here.";
export const PDF_FAILED = "Couldn't open this PDF.";

/** Why a PDF couldn't be opened: it needs a password, or it couldn't be read at all. */
export type PdfFailure = "locked" | "failed";

/** Documents already destroyed: pdf.js throws (synchronously) on any call to one of them. */
const closed = new WeakSet<PDFDocumentProxy>();

/** pdf.js, loaded in the browser only when a PDF is opened, with its worker. */
async function loadPdfJs() {
  const pdfjs = await import("pdfjs-dist");
  if (!pdfjs.GlobalWorkerOptions.workerSrc) {
    pdfjs.GlobalWorkerOptions.workerSrc = new URL(
      "pdfjs-dist/build/pdf.worker.min.mjs",
      import.meta.url,
    ).toString();
  }
  return pdfjs;
}

/**
 * Page `page` of the PDF at `url`, drawn on a canvas fitted to the viewer. Reports the page count
 * once the PDF has loaded, or why it couldn't be opened (`onFailed`). The file comes from the access-checked endpoint, same-origin, so the
 * session cookie goes with it.
 */
export function PdfPage({
  url,
  page,
  onLoaded,
  onFailed,
  fallback,
  strict = false,
}: {
  url: string;
  page: number;
  onLoaded: (pageCount: number) => void;
  /** It couldn't be opened, or a page couldn't be drawn (the caller can show page images). */
  onFailed?: (reason: PdfFailure) => void;
  fallback: (message: string) => ReactNode;
  /**
   * Fail on any part pdf.js can't decode (an image in a format it can't read), instead of drawing
   * the page without it: for when the pipeline's page images can be shown instead.
   */
  strict?: boolean;
}) {
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** The page last drawn on the canvas, so tests (and people) can tell it has caught up. */
  const [renderedPage, setRenderedPage] = useState(0);
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    let live = true;
    let destroy: (() => void) | null = null;
    let loaded: PDFDocumentProxy | null = null;
    void loadPdfJs()
      .then((pdfjs) => {
        if (!live) return null;
        const task = pdfjs.getDocument({
          url,
          ...pdfAssetOptions(pdfjs.version),
          stopAtErrors: strict,
        });
        destroy = () => void task.destroy();
        return task.promise;
      })
      .then((doc) => {
        if (!live || !doc) return;
        loaded = doc;
        setPdf(doc);
        onLoaded(doc.numPages);
      })
      .catch((err: unknown) => {
        if (!live) return;
        const name = (err as { name?: unknown } | null)?.name;
        const locked = name === "PasswordException";
        setError(locked ? PDF_LOCKED : PDF_FAILED);
        onFailed?.(locked ? "locked" : "failed");
      });
    return () => {
      live = false;
      // The render effect may still hold this document (Fast Refresh, a new URL): mark it closed
      // before destroying it, and drop it so the next load draws afresh.
      if (loaded) closed.add(loaded);
      destroy?.();
      setPdf(null);
    };
  }, [url, onLoaded, onFailed, strict]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const stage = canvas?.parentElement;
    if (!pdf || !canvas || !stage || closed.has(pdf)) return;
    let live = true;
    let task: RenderTask | null = null;
    // Inside a promise, so an error pdf.js throws synchronously is caught like any other.
    void Promise.resolve()
      .then(() => pdf.getPage(page))
      .then((p) => {
        if (!live) return;
        const natural = p.getViewport({ scale: 1 });
        const box = getComputedStyle(stage);
        const width =
          stage.clientWidth - parseFloat(box.paddingLeft) - parseFloat(box.paddingRight);
        const height =
          stage.clientHeight - parseFloat(box.paddingTop) - parseFloat(box.paddingBottom);
        const fit = Math.max(Math.min(width / natural.width, height / natural.height), 0.1);
        let scale = fit * (window.devicePixelRatio || 1) * OVERSAMPLE;
        const pixels = natural.width * natural.height * scale * scale;
        if (pixels > MAX_CANVAS_PIXELS) scale *= Math.sqrt(MAX_CANVAS_PIXELS / pixels);
        const viewport = p.getViewport({ scale });
        canvas.width = Math.floor(viewport.width);
        canvas.height = Math.floor(viewport.height);
        canvas.style.width = `${Math.floor(natural.width * fit)}px`;
        canvas.style.height = `${Math.floor(natural.height * fit)}px`;
        task = p.render({ canvas, viewport });
        return task.promise;
      })
      .then(() => {
        if (live) setRenderedPage(page);
      })
      .catch((err: unknown) => {
        const name = (err as { name?: unknown } | null)?.name;
        if (live && !closed.has(pdf) && name !== "RenderingCancelledException") {
          setError(PDF_FAILED);
          onFailed?.("failed");
        }
      });
    return () => {
      live = false;
      task?.cancel();
    };
  }, [pdf, page, onFailed]);

  if (error) return <>{fallback(error)}</>;
  return (
    <canvas
      ref={canvasRef}
      aria-label={`Page ${page}`}
      role="img"
      data-rendered-page={renderedPage || undefined}
      className="max-h-full max-w-full bg-white shadow-sm"
    />
  );
}
