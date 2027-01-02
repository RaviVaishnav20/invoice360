// Several photos of one invoice from the camera (S-16.3): the pages captured so far, how they
// change (add, retake, reorder, delete), and the link a "Retake page N" notification opens.

import { precheck, precheckCombined } from "@/lib/upload";

/**
 * One captured photo, already shrunk for upload. `url` shows its thumbnail; `originalSize` is its
 * size before it was shrunk, when it was.
 */
export type CapturedPage = { id: string; file: File; url: string; originalSize?: number };

export const OVERLAP_HINT = "Long receipt? Shoot top to bottom with a little overlap.";

const PAGE_EXTENSIONS = /\.(jpe?g|png|webp|heic|heif)$/i;

/** Whether `file` can be a page of one invoice: a photo or picture, not a PDF. */
export function canBePage(file: { type: string; name: string }): boolean {
  if (file.type) return file.type.toLowerCase().startsWith("image/");
  return PAGE_EXTENSIONS.test(file.name); // some phones send HEIC without a type
}

/** The pages with `page` added at the end. */
export function addPage(pages: readonly CapturedPage[], page: CapturedPage): CapturedPage[] {
  return [...pages, page];
}

/** The pages with the one with `id` swapped for `page`, in the same place. */
export function retakePage(
  pages: readonly CapturedPage[],
  id: string,
  page: CapturedPage,
): CapturedPage[] {
  return pages.map((p) => (p.id === id ? page : p));
}

/** The pages without the one with `id`. */
export function removePage(pages: readonly CapturedPage[], id: string): CapturedPage[] {
  return pages.filter((p) => p.id !== id);
}

/** The pages with the one with `id` moved to where the one with `overId` is. */
export function movePage(
  pages: readonly CapturedPage[],
  id: string,
  overId: string,
): CapturedPage[] {
  const from = pages.findIndex((p) => p.id === id);
  const to = pages.findIndex((p) => p.id === overId);
  if (from < 0 || to < 0 || from === to) return [...pages];
  const next = [...pages];
  const [moved] = next.splice(from, 1);
  next.splice(to, 0, moved);
  return next;
}

/** The page Retake replaces: the one picked, or else the last one taken. */
/**
 * The strip once `sent` has gone up as one document: only the pages added while it was sending
 * stay, in their order, ready to be sent next (S-36.10).
 */
export function afterSent(
  pages: readonly CapturedPage[],
  sent: readonly CapturedPage[],
): CapturedPage[] {
  const gone = new Set(sent.map((p) => p.id));
  return pages.filter((p) => !gone.has(p.id));
}

export function retakeTarget(pages: readonly CapturedPage[], selectedId: string | null) {
  return pages.find((p) => p.id === selectedId) ?? pages.at(-1) ?? null;
}

export type UploadPlan =
  | { ok: true; files: File[]; combine: boolean; name: string; originalSize?: number }
  | { ok: false; message: string };

/** What Done sends: one photo as it is, several as one document (`combine=true`). */
export function uploadPlan(pages: readonly CapturedPage[]): UploadPlan {
  const files = pages.map((p) => p.file);
  const shrunk = pages.some((p) => p.originalSize !== undefined);
  const originalSize = shrunk
    ? pages.reduce((sum, p) => sum + (p.originalSize ?? p.file.size), 0)
    : undefined;
  if (files.length === 0) return { ok: false, message: "Take a photo first." };
  if (files.length === 1) {
    const reason = precheck(files[0]);
    return reason
      ? { ok: false, message: reason }
      : { ok: true, files, combine: false, name: files[0].name, originalSize };
  }
  const reason = precheckCombined(files);
  if (reason) return { ok: false, message: reason };
  return {
    ok: true,
    files,
    combine: true,
    name: `${files.length} pages · ${files[0].name}`,
    originalSize,
  };
}

/** The Scan page's query key for the document open in its panel: a notification's link sets it,
 * and opening a scan sets it too, so coming back reopens the panel (S-34.10). */
export const SCAN_DOC_PARAM = "document";

/** What a `/scan?document=…&retake=…` link asks for (the notification of a failed check). */
export type ScanLink = { documentId: string; retakePage: number | null };

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The document and page a Scan link names; null when it names none or isn't well formed. */
export function parseScanLink(params: { get(name: string): string | null }): ScanLink | null {
  const documentId = params.get(SCAN_DOC_PARAM);
  if (!documentId || !UUID.test(documentId)) return null;
  const raw = params.get("retake");
  const page = raw !== null && /^[1-9]\d{0,3}$/.test(raw) ? Number(raw) : null;
  return { documentId, retakePage: page };
}
