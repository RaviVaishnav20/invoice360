"use client";

import { X } from "lucide-react";
import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";

import { Button } from "@/components/ui/button";
import { callApi } from "@/lib/api";
import {
  boxStyle,
  boxesProblem,
  fromPoints,
  moveBox,
  orderBoxes,
  parseReceipts,
  receiptsUrl,
  resizeBox,
  toPoint,
  type Box,
  type Corner,
  type Point,
} from "@/lib/receipt-boxes";
import { parseDocumentDetail, pageUrl, type ViewerDocument } from "@/lib/viewer";

type Drag =
  | { kind: "draw"; from: Point; to: Point }
  | { kind: "move"; index: number; from: Point; box: Box }
  | { kind: "resize"; index: number; corner: Corner; box: Box };

const CORNERS: { corner: Corner; className: string }[] = [
  { corner: "top-left", className: "-top-2.5 -left-2.5 cursor-nwse-resize" },
  { corner: "top-right", className: "-top-2.5 -right-2.5 cursor-nesw-resize" },
  { corner: "bottom-left", className: "-bottom-2.5 -left-2.5 cursor-nesw-resize" },
  { corner: "bottom-right", className: "-right-2.5 -bottom-2.5 cursor-nwse-resize" },
];

/**
 * "Mark the receipts" (S-34.12): the page of `documentId` with a box per receipt. Drag on the page
 * to draw a box; drag a box to move it, or a corner to resize it; × removes it. Saving crops each
 * box into a part of its own; `onSaved` gets the document as it is then.
 */
export function ReceiptMarker({
  documentId,
  onSaved,
  onCancel,
}: {
  documentId: string;
  onSaved: (doc: ViewerDocument) => void;
  onCancel: () => void;
}) {
  const [boxes, setBoxes] = useState<Box[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const page = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", receiptsUrl(documentId)).then((result) => {
      if (!live) return;
      if (result.ok) setBoxes(parseReceipts(result.data).boxes);
      else setLoadError(result.message);
    });
    return () => {
      live = false;
    };
  }, [documentId]);

  const point = (e: ReactPointerEvent): Point => {
    const rect = page.current?.getBoundingClientRect();
    return rect ? toPoint(e.clientX, e.clientY, rect) : { x: 0, y: 0 };
  };

  const start = (e: ReactPointerEvent, next: Drag) => {
    if (busy || e.button !== 0) return;
    e.preventDefault();
    e.stopPropagation();
    page.current?.setPointerCapture(e.pointerId);
    setError(null);
    setDrag(next);
  };

  // What the boxes look like with the drag so far.
  const shown = (() => {
    if (!boxes) return [];
    if (!drag) return boxes;
    if (drag.kind === "draw") {
      const box = fromPoints(drag.from, drag.to);
      return box ? [...boxes, box] : boxes;
    }
    return boxes;
  })();

  const onMove = (e: ReactPointerEvent) => {
    if (!drag || !boxes) return;
    const at = point(e);
    if (drag.kind === "draw") {
      setDrag({ ...drag, to: at });
      return;
    }
    const next =
      drag.kind === "move"
        ? moveBox(drag.box, at.x - drag.from.x, at.y - drag.from.y)
        : resizeBox(drag.box, drag.corner, at);
    setBoxes(boxes.map((b, i) => (i === drag.index ? next : b)));
  };

  const onUp = () => {
    if (drag?.kind === "draw" && boxes) {
      const box = fromPoints(drag.from, drag.to);
      if (box) setBoxes([...boxes, box]);
    }
    setDrag(null);
  };

  const remove = (index: number) => {
    if (!boxes) return;
    setError(null);
    setBoxes(boxes.filter((_, i) => i !== index));
  };

  const save = async () => {
    if (!boxes) return;
    const ordered = orderBoxes(boxes);
    const problem = boxesProblem(ordered);
    if (problem) {
      setError(problem);
      return;
    }
    setBusy(true);
    setError(null);
    const result = await callApi<unknown>("PUT", receiptsUrl(documentId), { boxes: ordered });
    setBusy(false);
    const doc = result.ok ? parseDocumentDetail(result.data) : null;
    if (doc) onSaved(doc);
    else setError(result.ok ? "Couldn't save the receipts." : result.message);
  };

  if (loadError) {
    return (
      <div className="flex flex-col gap-2 p-4">
        <p role="alert" className="text-sm text-destructive">
          {loadError}
        </p>
        <Button size="sm" variant="outline" className="self-start" onClick={onCancel}>
          Back
        </Button>
      </div>
    );
  }

  const count = boxes?.length ?? 0;
  // Numbers follow the order the receipts are read in, as their parts will be.
  const numbers = new Map(orderBoxes(shown).map((b, n) => [b, n + 1]));

  return (
    <div data-testid="receipt-marker" className="flex min-h-0 flex-1 flex-col">
      <div className="flex flex-col gap-2 border-b px-4 py-3">
        <p className="text-sm text-muted-foreground">
          Drag on the photo to draw a box around each receipt. Drag a box to move it, or its corners
          to resize it.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            disabled={busy || boxes === null || count === 0}
            onClick={() => void save()}
          >
            {count === 1 ? "Save 1 receipt" : `Save ${count} receipts`}
          </Button>
          <Button size="sm" variant="outline" disabled={busy} onClick={onCancel}>
            Cancel
          </Button>
          {busy && (
            <span role="status" className="text-xs text-muted-foreground">
              Cropping…
            </span>
          )}
        </div>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
      </div>
      <div className="flex min-h-0 flex-1 items-start justify-center overflow-auto bg-muted/40 p-4">
        {boxes === null ? (
          <div aria-busy="true" className="h-64 w-full animate-pulse rounded-lg bg-muted" />
        ) : (
          <div
            ref={page}
            data-testid="receipt-page"
            className="relative inline-block cursor-crosshair touch-none select-none"
            onPointerDown={(e) => {
              const at = point(e);
              start(e, { kind: "draw", from: at, to: at });
            }}
            onPointerMove={onMove}
            onPointerUp={onUp}
            onPointerCancel={() => setDrag(null)}
          >
            {/* eslint-disable-next-line @next/next/no-img-element -- an access-checked API image */}
            <img
              src={pageUrl(documentId, 1)}
              alt="The photo to mark"
              draggable={false}
              className="block h-auto max-h-[calc(100dvh-13rem)] w-auto max-w-full rounded-sm"
            />
            {shown.map((box, i) => {
              const drawing = drag?.kind === "draw" && i === boxes.length;
              const n = numbers.get(box) ?? i + 1;
              return (
                <div
                  key={i}
                  data-testid="receipt-box"
                  aria-label={`Receipt ${n}`}
                  style={boxStyle(box)}
                  className="absolute cursor-move border-2 border-primary bg-primary/10"
                  onPointerDown={(e) =>
                    !drawing && start(e, { kind: "move", index: i, from: point(e), box })
                  }
                >
                  <span className="absolute top-1 left-1 rounded bg-primary px-1.5 text-xs font-medium text-primary-foreground tabular-nums">
                    {n}
                  </span>
                  {!drawing && (
                    <>
                      <button
                        type="button"
                        aria-label={`Remove receipt ${n}`}
                        className="absolute top-1 right-1 grid size-6 place-items-center rounded-full bg-background/90 text-foreground shadow-sm hover:bg-background"
                        onPointerDown={(e) => e.stopPropagation()}
                        onClick={() => remove(i)}
                      >
                        <X className="size-3.5" aria-hidden />
                      </button>
                      {CORNERS.map(({ corner, className }) => (
                        <span
                          key={corner}
                          aria-hidden
                          data-corner={corner}
                          className={`absolute size-5 rounded-full border-2 border-primary bg-background ${className}`}
                          onPointerDown={(e) => start(e, { kind: "resize", index: i, corner, box })}
                        />
                      ))}
                    </>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
