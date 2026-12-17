// What the document viewer shows and how it moves (S-3.3). Every file is fetched through the
// API's access-checked endpoints: /documents/{id}/file and /documents/{id}/pages/{n}.

import { VIEWABLE_IMAGES } from "@/lib/upload";

export type ViewerPage = { pageNo: number; mime: string };

export type ViewerDocument = {
  id: string;
  filename: string;
  mime: string;
  status: string;
  hasFile: boolean;
  pages: ViewerPage[];
};

/** What to draw: a PDF (with pdf.js), a list of images (one per page), or nothing to show. */
export type ViewSource =
  { kind: "pdf"; url: string } | { kind: "images"; urls: string[] } | { kind: "none" };

const PDF = "application/pdf";

const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);

const record = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};

/** `GET /documents/{id}` → ViewerDocument, or null when the body isn't one. */
export function parseDocumentDetail(body: unknown): ViewerDocument | null {
  const d = record(body);
  const id = text(d.id);
  if (!id) return null;
  const pages = (Array.isArray(d.pages) ? d.pages : [])
    .flatMap((row: unknown): ViewerPage[] => {
      const p = record(row);
      return typeof p.page_no === "number" && p.page_no >= 1
        ? [{ pageNo: p.page_no, mime: text(p.mime) ?? "" }]
        : [];
    })
    .sort((a, b) => a.pageNo - b.pageNo);
  return {
    id,
    filename: text(d.original_filename) ?? "Untitled",
    mime: text(d.mime) ?? "",
    status: text(d.status) ?? "queued",
    hasFile: d.has_file === true,
    pages,
  };
}

export const fileUrl = (id: string) => `/api/documents/${encodeURIComponent(id)}/file`;
export const pageUrl = (id: string, pageNo: number) =>
  `/api/documents/${encodeURIComponent(id)}/pages/${pageNo}`;

/**
 * A PDF is read from its file with pdf.js. An image document shows its pages once the browser can
 * show every one of them (after preprocessing they are upright JPEGs or PNGs, even for a HEIC);
 * until then, its file. A combined document (no single file) is its pages, each a photo. Anything
 * else has nothing to show.
 */
export function viewSource(doc: ViewerDocument): ViewSource {
  const pageUrls = (pages: ViewerPage[]) => pages.map((p) => pageUrl(doc.id, p.pageNo));
  if (doc.hasFile && doc.mime === PDF) return { kind: "pdf", url: fileUrl(doc.id) };
  if (doc.pages.length > 0 && doc.pages.every((p) => VIEWABLE_IMAGES.has(p.mime)))
    return { kind: "images", urls: pageUrls(doc.pages) };
  if (doc.hasFile && doc.mime.startsWith("image/"))
    return { kind: "images", urls: [fileUrl(doc.id)] };
  const images = doc.pages.filter((p) => p.mime.startsWith("image/"));
  if (images.length > 0)
    return { kind: "images", urls: images.map((p) => pageUrl(doc.id, p.pageNo)) };
  return { kind: "none" };
}

/** The link to open the file in a new tab, when there is a single file. */
export function openUrl(doc: ViewerDocument): string | null {
  return doc.hasFile ? fileUrl(doc.id) : null;
}

// --- Page, zoom and rotation ---

/** Page `n` kept within 1…count. */
export function clampPage(n: number, count: number): number {
  if (count < 1) return 1;
  return Math.min(Math.max(1, Math.round(n)), count);
}

export const MIN_ZOOM = 0.5;
export const MAX_ZOOM = 5;
export const ZOOM_STEP = 1.25;

export function clampZoom(zoom: number): number {
  return Math.min(Math.max(zoom, MIN_ZOOM), MAX_ZOOM);
}

export const zoomIn = (zoom: number) => clampZoom(Math.round(zoom * ZOOM_STEP * 100) / 100);
export const zoomOut = (zoom: number) => clampZoom(Math.round((zoom / ZOOM_STEP) * 100) / 100);

export type Rotation = 0 | 90 | 180 | 270;

/** A quarter turn clockwise. */
export function rotateRight(rotation: Rotation): Rotation {
  return ((rotation + 90) % 360) as Rotation;
}

/** "120%". */
export function zoomLabel(zoom: number): string {
  return `${Math.round(zoom * 100)}%`;
}

export type View = { zoom: number; rotation: Rotation; x: number; y: number };

export const INITIAL_VIEW: View = { zoom: 1, rotation: 0, x: 0, y: 0 };

/** The CSS transform for a view: pan, then zoom, then rotate, about the stage's centre. */
export function viewTransform(view: View): string {
  return `translate(${view.x}px, ${view.y}px) scale(${view.zoom}) rotate(${view.rotation}deg)`;
}
