// What the document viewer shows and how it moves (S-3.3). Every file is fetched through the
// API's access-checked endpoints: /documents/{id}/file and /documents/{id}/pages/{n}.

import { apiErrorMessage, type ApiResult } from "@/lib/api";
import { parsePasswordPrompt, type PasswordPrompt } from "@/lib/password-prompt";
import { parseDocumentSource, type DocumentSource } from "@/lib/source-email";
import { parseSplitFields, parseSplitParts, type SplitPart } from "@/lib/splits";
import { parseUserKind, type KindChoice, type UserKind } from "@/lib/upload-kind";
import {
  TOO_LARGE,
  VIEWABLE_IMAGES,
  canReplace,
  fileVersion,
  precheck,
  shownReason,
  versioned,
} from "@/lib/upload";

export type ViewerPage = { pageNo: number; mime: string };

export type ViewerDocument = {
  id: string;
  filename: string;
  mime: string;
  status: string;
  hasFile: boolean;
  pages: ViewerPage[];
  /** Why it stopped (`rejection_reason`), or null. */
  reason: string | null;
  /** Pages that failed the quality check, while the document is an unclear image (S-6.3). */
  failedPages: number[];
  /** Changes when the file is replaced, so the browser doesn't show the old one from cache. */
  version: string;
  /** The contract read from it, for a service contract (S-21.4); null otherwise. */
  contractId: string | null;
  /** The statement read from it, for a bank or card statement (S-25.3); null otherwise. The
   * first one when the PDF joins several, all of which are in `statements` (S-34.7). */
  statementId: string | null;
  statements: StatementPart[];
  /** The password prompt, while it is `password_needed` (S-24.3); null otherwise. */
  password: PasswordPrompt | null;
  /** On a part cut from a document holding several bills: that document (S-34.11). */
  splitFrom: string | null;
  /** The parts of its split in page order: its own when `split`, its original's when a part. */
  splitParts: SplitPart[];
  /** The file name of the original a part was cut from. */
  splitFromFilename: string | null;
  /** The document whose receipts can be marked from this one (S-34.12): itself, or a crop's
   * original; null when there are none to mark. */
  markReceiptsOn: string | null;
  /** What the user said it is (S-34.21); null is "Detect automatically". */
  userKind: UserKind | null;
  /** In review because it isn't what the user said: what it looks like instead. */
  looksLike: UserKind | null;
  /** A statement saved without pages the AI model couldn't read (S-34.31): those pages. */
  unreadPages: number[];
  /** Its invoice has the user's corrections, which "Read again as…" replaces (S-36.6). */
  corrected: boolean;
} & DocumentSource;

/**
 * What to draw: a PDF (with pdf.js), a list of images (one per page), or nothing to show. A PDF
 * also carries its rendered page images, shown instead when pdf.js can't open it: a protected PDF
 * stays encrypted on disk even after its password opened it (S-24.3).
 */
export type ViewSource =
  | { kind: "pdf"; url: string; pageUrls: string[] }
  | { kind: "images"; urls: string[] }
  | { kind: "table" }
  | { kind: "none" };

const PDF = "application/pdf";
/** CSV and Excel statements (S-25.4): read as tables, with no page images. */
const TABLES = new Set([
  "text/csv",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
]);

const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);

const record = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};

const pageNumbers = (value: unknown): number[] =>
  Array.isArray(value)
    ? value.filter((n): n is number => typeof n === "number" && Number.isInteger(n) && n >= 1)
    : [];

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
    reason: text(d.rejection_reason),
    failedPages: pageNumbers(d.failed_pages),
    version: fileVersion(d.sha256),
    contractId: text(d.contract_id),
    statementId: text(d.statement_id),
    statements: parseStatementParts(d.statements),
    password: d.status === "password_needed" ? parsePasswordPrompt(d.password) : null,
    splitFrom: parseSplitFields(d).splitFrom,
    splitParts: parseSplitParts(d.split_parts),
    splitFromFilename: text(d.split_from_filename),
    markReceiptsOn: text(d.mark_receipts_on),
    userKind: parseUserKind(d.user_kind),
    looksLike: parseUserKind(d.looks_like),
    unreadPages: pageNumbers(d.unread_pages),
    corrected: d.corrected === true,
    ...parseDocumentSource(d),
  };
}

export const fileUrl = (id: string) => `/api/documents/${encodeURIComponent(id)}/file`;
export const pageUrl = (id: string, pageNo: number) =>
  `/api/documents/${encodeURIComponent(id)}/pages/${pageNo}`;

/**
 * Where pdf.js finds its run-time data (S-36.10): the WebAssembly decoders for JBIG2 and JPEG 2000
 * scans, character maps, the standard fonts and colour profiles. `scripts/copy-pdfjs-assets.mjs`
 * puts them in public/pdfjs/<version>/.
 */
export function pdfAssetOptions(version: string) {
  const base = `/pdfjs/${version}`;
  return {
    wasmUrl: `${base}/wasm/`,
    cMapUrl: `${base}/cmaps/`,
    cMapPacked: true,
    standardFontDataUrl: `${base}/standard_fonts/`,
    iccUrl: `${base}/iccs/`,
  };
}

/**
 * A PDF is read from its file with pdf.js. An image document shows its pages once the browser can
 * show every one of them (after preprocessing they are upright JPEGs or PNGs, even for a HEIC);
 * until then, its file. A combined document (no single file) is its pages, each a photo. Anything
 * else has nothing to show.
 */
export function viewSource(doc: ViewerDocument): ViewSource {
  const file = versioned(fileUrl(doc.id), doc.version);
  const pageUrls = (pages: ViewerPage[]) =>
    pages.map((p) => versioned(pageUrl(doc.id, p.pageNo), doc.version));
  if (doc.hasFile && TABLES.has(doc.mime)) return { kind: "table" };
  if (doc.hasFile && doc.mime === PDF) {
    const rendered = doc.pages.filter((p) => VIEWABLE_IMAGES.has(p.mime));
    return { kind: "pdf", url: file, pageUrls: pageUrls(rendered) };
  }
  if (doc.pages.length > 0 && doc.pages.every((p) => VIEWABLE_IMAGES.has(p.mime)))
    return { kind: "images", urls: pageUrls(doc.pages) };
  if (doc.hasFile && doc.mime.startsWith("image/")) return { kind: "images", urls: [file] };
  const images = doc.pages.filter((p) => p.mime.startsWith("image/"));
  if (images.length > 0) return { kind: "images", urls: pageUrls(images) };
  return { kind: "none" };
}

/** The link to open the file in a new tab, when there is a single file. */
export function openUrl(doc: ViewerDocument): string | null {
  return doc.hasFile ? versioned(fileUrl(doc.id), doc.version) : null;
}

// --- Fixing a stopped document (S-6.3) ---

export type Fixes = {
  /** Why it stopped, in words the user can act on; null when it hasn't. */
  reason: string | null;
  /** "Replace file": upload a new file for the same document. */
  replace: boolean;
  /** "Try again": run the same file again, for a document stopped as unclear or failed (S-34.14). */
  tryAgain: boolean;
  /** "It is a bill — process anyway". */
  processAnyway: boolean;
  /** Not what the user said (S-34.21): read it as what it looks like, or keep their kind. */
  mismatch: { said: UserKind; looksLike: UserKind } | null;
  /** "Retake page N", for a document combined from several photos: the pages that failed. */
  retakePages: number[];
  /** The password prompt of a protected PDF (S-24.3), while it has tries left. */
  password: PasswordPrompt | null;
  /** Statement pages the AI model couldn't read (S-34.31): "Retry" or "Continue without". */
  unreadPages: number[];
};

/** What the document panel offers for `doc`. */
export function fixesFor(doc: ViewerDocument): Fixes {
  const replace = canReplace(doc.status);
  const combined = !doc.hasFile && doc.pages.length > 1;
  return {
    reason: shownReason(doc),
    replace,
    tryAgain: doc.status === "unclear_image" || doc.status === "failed",
    processAnyway: doc.status === "not_a_bill",
    mismatch:
      doc.status === "needs_review" && doc.userKind && doc.looksLike
        ? { said: doc.userKind, looksLike: doc.looksLike }
        : null,
    retakePages: replace && combined ? doc.failedPages : [],
    password: doc.password && doc.password.attemptsLeft > 0 ? doc.password : null,
    unreadPages: doc.status === "needs_review" ? doc.unreadPages : [],
  };
}

/** "page 16", "pages 3 and 16", "pages 1, 3 and 16". */
export function pagesLabel(pages: number[]): string {
  if (pages.length === 1) return `page ${pages[0]}`;
  return `pages ${pages.slice(0, -1).join(", ")} and ${pages[pages.length - 1]}`;
}

/** The two buttons for statement pages the AI model couldn't read (S-34.31). */
export function unreadPagesActions(pages: number[]): { retry: string; skip: string } {
  return {
    retry: `Retry ${pagesLabel(pages)}`,
    skip: pages.length === 1 ? "Continue without it" : "Continue without them",
  };
}

export const replaceUrl = (id: string) => `/documents/${encodeURIComponent(id)}/replace`;
export const retakeUrl = (id: string, pageNo: number) =>
  `/documents/${encodeURIComponent(id)}/pages/${pageNo}/replace`;
export const tryAgainUrl = (id: string) => `/documents/${encodeURIComponent(id)}/try-again`;
export const processAnywayUrl = (id: string) =>
  `/documents/${encodeURIComponent(id)}/process-anyway`;
export const keepKindUrl = (id: string) => `/documents/${encodeURIComponent(id)}/keep-kind`;
export const retryPagesUrl = (id: string) => `/documents/${encodeURIComponent(id)}/retry-pages`;
export const skipPagesUrl = (id: string) => `/documents/${encodeURIComponent(id)}/skip-pages`;

// --- What the user says it is (S-34.21) ---

/** Statuses a document can be read again from with "Read again as…": finished or stopped. */
const READ_AGAIN = new Set(["processed", "needs_review", "not_a_bill", "unclear_image", "failed"]);

/** "Read again as…" is offered for `doc`. */
export const canReadAgain = (doc: ViewerDocument): boolean => READ_AGAIN.has(doc.status);

/** Read `id` again as `choice`: `POST /documents/{id}/read-as`. Resolves to the document as it
 * now is, or a message to show. */
export async function readAgainAs(
  id: string,
  choice: KindChoice,
): Promise<ApiResult<ViewerDocument>> {
  let res: Response;
  try {
    res = await fetch(`/api/documents/${encodeURIComponent(id)}/read-as`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ kind: choice }),
      cache: "no-store",
    });
  } catch {
    return { ok: false, status: 0, message: apiErrorMessage(0, null) };
  }
  if (res.status === 401) {
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.assign("/sign-in");
    return { ok: false, status: 401, message: "Signed out." };
  }
  return readFixReply(res.status, await res.json().catch(() => null));
}

/** The page of the contract read from `doc`, once it is processed; null otherwise. */
export function contractHref(doc: ViewerDocument): string | null {
  return doc.contractId && doc.status === "processed"
    ? `/contracts/${encodeURIComponent(doc.contractId)}`
    : null;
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

/** Turn the API's reply to a fix into the document as it now is, or a message to show. */
export function readFixReply(status: number, body: unknown): ApiResult<ViewerDocument> {
  if (status === 200) {
    const doc = parseDocumentDetail(body);
    if (doc) return { ok: true, data: doc };
  }
  // A refused file (wrong type, too large) is a 422 whose detail is written for the user.
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (status === 422 && typeof detail === "string" && detail)
    return { ok: false, status, message: detail };
  if (status === 413) return { ok: false, status, message: TOO_LARGE };
  return { ok: false, status, message: apiErrorMessage(status, body) };
}

/**
 * Send a fix: `POST /api{path}`, with `file` as the new file when given. Resolves to the document
 * as it now is (the pipeline may already have moved it on), or a message to show.
 */
export async function sendFix(path: string, file?: File): Promise<ApiResult<ViewerDocument>> {
  const tooBig = file ? precheck(file) : null;
  if (tooBig) return { ok: false, status: 0, message: tooBig };
  let body: FormData | undefined;
  if (file) {
    body = new FormData();
    body.append("file", file, file.name);
  }
  let res: Response;
  try {
    res = await fetch(`/api${path}`, { method: "POST", body, cache: "no-store" });
  } catch {
    return { ok: false, status: 0, message: apiErrorMessage(0, null) };
  }
  if (res.status === 401) {
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.assign("/sign-in");
    return { ok: false, status: 401, message: "Signed out." };
  }
  return readFixReply(res.status, await res.json().catch(() => null));
}

// --- Statements joined in one PDF (S-34.7) ---

/** One statement read from a document. */
export type StatementPart = {
  id: string;
  partNo: number;
  periodStart: string | null;
  periodEnd: string | null;
  /** "failed" when its balances don't add up. */
  checkStatus: string | null;
};

export function parseStatementParts(value: unknown): StatementPart[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item: unknown): StatementPart[] => {
    const r = item !== null && typeof item === "object" ? (item as Record<string, unknown>) : {};
    const id = typeof r.id === "string" && r.id ? r.id : null;
    if (!id) return [];
    const str = (v: unknown) => (typeof v === "string" && v ? v : null);
    return [
      {
        id,
        partNo: typeof r.part_no === "number" ? r.part_no : 1,
        periodStart: str(r.period_start),
        periodEnd: str(r.period_end),
        checkStatus: str(r.check_status),
      },
    ];
  });
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "Mar 2025" for a part's period (its end, else its start), else "Statement 3". */
export function partLabel(part: StatementPart): string {
  const day = part.periodEnd ?? part.periodStart;
  const match = day ? /^(\d{4})-(\d{2})-\d{2}$/.exec(day) : null;
  return match ? `${MONTHS[Number(match[2]) - 1]} ${match[1]}` : `Statement ${part.partNo}`;
}
