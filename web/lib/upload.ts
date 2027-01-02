// Uploading files and reading the documents list (S-3.2). The upload goes through XMLHttpRequest,
// not fetch, because only XHR reports upload progress.

import { apiErrorMessage } from "@/lib/api";
import type { Box } from "@/lib/receipt-boxes";
import { parseDocumentSource, type SourceEmail } from "@/lib/source-email";
import type { UserKind } from "@/lib/upload-kind";

/** Same limits as the API (api/app/documents/service.py). */
export const MAX_FILE_BYTES = 25 * 1024 * 1024;
export const MAX_FILES_PER_REQUEST = 50;
/** The body size the web app passes through to the API (next.config.ts), less room for form
 * overhead. */
export const MAX_REQUEST_BYTES = 99 * 1024 * 1024;
export const TOO_LARGE = "Larger than 25 MB.";
export const TOO_MANY = `Combine at most ${MAX_FILES_PER_REQUEST} files at a time.`;
export const TOO_BIG_TOGETHER = "Together these are over 99 MB. Combine fewer photos.";
export const ACCEPTED_TYPES = "JPG, PNG, WebP, HEIC, PDF or TXT";
/** For the file picker only; the API checks each file's first bytes whatever its name. */
export const ACCEPT_ATTR =
  ".jpg,.jpeg,.png,.webp,.heic,.heif,.pdf,.txt,image/*,application/pdf,text/plain";
/** Bank and card statements downloaded as spreadsheets (S-25.4), read as tables. */
export const STATEMENT_TYPES = "CSV or XLSX";
export const TABLE_ACCEPT_ATTR =
  ".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
/** On the Upload tab a ZIP (S-17.1, unpacked on the server) and a spreadsheet statement are also
 * accepted. */
export const UPLOAD_ACCEPT_ATTR = `${ACCEPT_ATTR},${TABLE_ACCEPT_ATTR},.zip,application/zip`;
/** A ZIP goes up in one request, so it may be as large as a request (the API's limit too). */
export const MAX_ZIP_BYTES = MAX_REQUEST_BYTES;
export const ZIP_TOO_LARGE = "Larger than 99 MB. Split it into smaller ZIPs.";
/** How many single-file uploads run at once. */
export const UPLOAD_CONCURRENCY = 3;

const FALLBACK = "Something went wrong. Try again in a moment.";

export type FileOutcome = "stored" | "duplicate" | "rejected";

export type FileResult = {
  filename: string;
  status: FileOutcome;
  documentId: string | null;
  duplicateOf: string | null;
  reason: string | null;
  /** The ZIP this file came out of; `filename` is then its path inside the ZIP (S-17.1). */
  archive: string | null;
};

export type UploadResponse = { batchId: string | null; results: FileResult[] };

export type UploadAttempt =
  | { ok: true; data: UploadResponse }
  | {
      ok: false;
      status: number;
      message: string;
      /** On a 429: the seconds the server asked to wait (`Retry-After`), when it said. */
      retryAfter?: number;
    };

/** How many times one upload is sent when the server keeps answering 429. */
export const MAX_UPLOAD_TRIES = 6;
/** The wait after a 429 that gave no usable `Retry-After`. */
export const DEFAULT_RETRY_SECONDS = 5;
/** The longest wait honoured; the upload limit is per minute, so a minute always clears it. */
export const MAX_RETRY_SECONDS = 60;

const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);

const record = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};

/** `POST /documents` (201 or 422) → UploadResponse, or null when the body isn't one. */
export function parseUploadResponse(body: unknown): UploadResponse | null {
  const b = record(body);
  if (!Array.isArray(b.results)) return null;
  const results = b.results.flatMap((row: unknown): FileResult[] => {
    const r = record(row);
    const status = r.status;
    if (status !== "stored" && status !== "duplicate" && status !== "rejected") return [];
    return [
      {
        filename: text(r.filename) ?? "",
        status,
        documentId: text(r.document_id),
        duplicateOf: text(r.duplicate_of),
        reason: text(r.reason),
        archive: text(r.archive),
      },
    ];
  });
  return { batchId: text(b.batch_id), results };
}

/** The line shown under a file once its upload has finished. */
export function resultLabel(result: Pick<FileResult, "status" | "reason">): string {
  if (result.status === "stored") return "Uploaded";
  if (result.status === "duplicate") return "Already uploaded";
  return result.reason ?? "Not uploaded.";
}

/** A reason to refuse a combined upload of `files` before sending it, or null. */
export function precheckCombined(files: readonly { size: number }[]): string | null {
  if (files.length > MAX_FILES_PER_REQUEST) return TOO_MANY;
  const total = files.reduce((sum, f) => sum + f.size, 0);
  return total > MAX_REQUEST_BYTES ? TOO_BIG_TOGETHER : null;
}

/** A reason to refuse the file before sending it, or null. */
export function precheck(file: { size: number }): string | null {
  return file.size > MAX_FILE_BYTES ? TOO_LARGE : null;
}

export function isZipName(name: string): boolean {
  return name.toLowerCase().endsWith(".zip");
}

/** `precheck` for the Upload tab, where a ZIP may be larger than a single file. */
export function precheckUpload(file: { name: string; size: number }): string | null {
  if (isZipName(file.name)) return file.size > MAX_ZIP_BYTES ? ZIP_TOO_LARGE : null;
  return precheck(file);
}

/** "12 uploaded · 3 skipped" for the files that came out of one ZIP. */
export function archiveSummary(results: readonly Pick<FileResult, "status">[]): string {
  const n = (status: FileOutcome) => results.filter((r) => r.status === status).length;
  const parts = [
    [n("stored"), "uploaded"],
    [n("duplicate"), "already uploaded"],
    [n("rejected"), "skipped"],
  ] as const;
  return parts
    .filter(([count]) => count > 0)
    .map(([count, label]) => `${count} ${label}`)
    .join(" · ");
}

/**
 * Send `files` in one `POST /documents`, with what the user says they are (`kind`). `onProgress` gets 0–1 as the body goes up. A 422 that
 * carries per-file results (nothing was stored) is still a result, not an error. A 429 (too many
 * uploads this minute, e.g. a folder of 80 photos) is sent again after the time the server gives.
 */
export function uploadFiles(
  files: readonly File[],
  options: { batchId?: string | null; combine?: boolean; kind?: UserKind | null },
  onProgress: (fraction: number) => void,
): Promise<UploadAttempt> {
  return retryOnTooMany(() => sendUpload(files, options, onProgress), {
    onRetry: () => onProgress(0),
  });
}

/**
 * Run `attempt` until it isn't a 429, waiting `Retry-After` seconds (within bounds) between tries,
 * at most `MAX_UPLOAD_TRIES` times. The last 429 is returned as it is.
 */
export async function retryOnTooMany(
  attempt: () => Promise<UploadAttempt>,
  options: {
    onRetry?: (seconds: number) => void;
    sleep?: (ms: number) => Promise<void>;
    tries?: number;
  } = {},
): Promise<UploadAttempt> {
  const sleep = options.sleep ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)));
  const tries = options.tries ?? MAX_UPLOAD_TRIES;
  for (let n = 1; ; n++) {
    const result = await attempt();
    if (result.ok || result.status !== 429 || n >= tries) return result;
    const seconds = retryDelaySeconds(result.retryAfter);
    options.onRetry?.(seconds);
    await sleep(seconds * 1000);
  }
}

/** The seconds to wait after a 429 whose `Retry-After` was `retryAfter`. */
export function retryDelaySeconds(retryAfter: number | undefined): number {
  if (retryAfter === undefined || !Number.isFinite(retryAfter) || retryAfter < 0) {
    return DEFAULT_RETRY_SECONDS;
  }
  return Math.min(Math.max(retryAfter, 1), MAX_RETRY_SECONDS);
}

/** `Retry-After` in seconds: a number of seconds or an HTTP date; undefined when neither. */
export function parseRetryAfter(
  header: string | null,
  now: number = Date.now(),
): number | undefined {
  if (!header) return undefined;
  const value = header.trim();
  if (/^\d+$/.test(value)) return Number(value);
  const at = Date.parse(value);
  if (Number.isNaN(at)) return undefined;
  return Math.max(0, Math.ceil((at - now) / 1000));
}

/** One `POST /documents` through XHR (for upload progress). */
function sendUpload(
  files: readonly File[],
  options: { batchId?: string | null; combine?: boolean; kind?: UserKind | null },
  onProgress: (fraction: number) => void,
): Promise<UploadAttempt> {
  const form = new FormData();
  for (const file of files) form.append("files", file, file.name);
  if (options.batchId) form.append("batch_id", options.batchId);
  if (options.combine) form.append("combine", "true");
  // What the user says the files are (S-34.21); none is "Detect automatically".
  if (options.kind) form.append("kind", options.kind);

  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/documents");
    xhr.responseType = "text";
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) onProgress(event.loaded / event.total);
    };
    xhr.onerror = () => resolve({ ok: false, status: 0, message: FALLBACK });
    xhr.onabort = () => resolve({ ok: false, status: 0, message: FALLBACK });
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        body = null;
      }
      resolve(readUploadReply(xhr.status, body, xhr.getResponseHeader("Retry-After")));
    };
    xhr.send(form);
  });
}

/** Turn the API's reply to an upload into an UploadAttempt. */
export function readUploadReply(
  status: number,
  body: unknown,
  retryAfter: string | null = null,
): UploadAttempt {
  if (status === 401) {
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.assign("/sign-in");
    return { ok: false, status, message: "Signed out." };
  }
  if (status === 201 || status === 422) {
    const data = parseUploadResponse(body);
    if (data) return { ok: true, data };
    // A 422 without results is a refused request, e.g. too many files: its detail is safe.
    const detail = text(record(body).detail);
    if (status === 422 && detail) return { ok: false, status, message: detail };
  }
  if (status === 413) return { ok: false, status, message: TOO_LARGE };
  if (status === 429) {
    return {
      ok: false,
      status,
      message: apiErrorMessage(status, body),
      retryAfter: parseRetryAfter(retryAfter),
    };
  }
  return { ok: false, status, message: apiErrorMessage(status, body) };
}

/** Run `task` over `items`, at most `limit` at a time. */
export async function runPool<T>(
  items: readonly T[],
  limit: number,
  task: (item: T) => Promise<void>,
): Promise<void> {
  let next = 0;
  const worker = async () => {
    while (next < items.length) {
      const item = items[next++];
      await task(item);
    }
  };
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
}

/**
 * Upload `items` one request each, into one batch: one at a time until a file is stored and the
 * batch exists (its reply gives the batch id), then the rest `UPLOAD_CONCURRENCY` at a time.
 */
export async function uploadIntoOneBatch<T>(
  items: readonly T[],
  send: (item: T, batchId: string | null) => Promise<UploadAttempt>,
): Promise<void> {
  let batchId: string | null = null;
  let i = 0;
  while (i < items.length && batchId === null) {
    const attempt = await send(items[i++], null);
    if (attempt.ok) batchId = attempt.data.batchId;
  }
  await runPool(items.slice(i), UPLOAD_CONCURRENCY, async (item) => {
    await send(item, batchId);
  });
}

// --- The documents list ---

export type DocumentStatus =
  | "queued"
  | "preprocessing"
  | "quality"
  | "triage"
  | "extracting"
  | "validating"
  | "processed"
  | "needs_review"
  | "not_a_bill"
  | "unclear_image"
  | "duplicate"
  | "password_needed"
  | "failed"
  | "merged"
  | "paused"
  | "split";

export type RecentDocument = {
  id: string;
  filename: string;
  mime: string;
  status: string;
  pageCount: number;
  hasFile: boolean;
  createdAt: string;
  /** Why the document stopped (`rejection_reason`), e.g. "Too blurry — hold steady and retake". */
  reason: string | null;
  /** Changes when the file is replaced (S-6.3), so a stale thumbnail isn't shown. */
  version: string;
  /** The document its pages were added to, when `merged` (S-17.3). */
  mergedInto?: string | null;
  /** On a part cut from a document holding several bills: that document and its pages (S-34.11). */
  splitFrom?: string | null;
  splitFirstPage?: number | null;
  splitLastPage?: number | null;
  /** On a crop of a photo or page holding several receipts: its box (S-34.12). */
  splitBox?: Box | null;
  /** What triage said it is, e.g. `contract` (S-21.4). */
  docKind?: string | null;
  /** The email it was imported from and its Gmail account (S-34.2); null for an upload. */
  sourceEmail?: SourceEmail | null;
  gmailAccount?: string | null;
  /** Its invoice has the user's corrections, which reading it again replaces (S-36.6). */
  corrected?: boolean;
};

/** Asked before a merge, a split or "Read again as…" of a corrected invoice (S-36.6). */
export const REREAD_QUESTION =
  "Read it again? Your corrections are replaced by the new reading, and it goes back to Review.";

/** `REREAD_QUESTION` when any of `ids` is a corrected document; null when there's nothing to lose. */
export function rereadQuestion(
  documents: readonly Pick<RecentDocument, "id" | "corrected">[],
  ids: readonly string[],
): string | null {
  return documents.some((d) => d.corrected && ids.includes(d.id)) ? REREAD_QUESTION : null;
}

/** `GET /documents` → its items; rows that don't fit are dropped. */
export function parseDocumentList(body: unknown): RecentDocument[] {
  const items = record(body).items;
  if (!Array.isArray(items)) return [];
  return items.flatMap((row: unknown): RecentDocument[] => {
    const d = record(row);
    const id = text(d.id);
    if (!id) return [];
    return [
      {
        id,
        filename: text(d.original_filename) ?? "Untitled",
        mime: text(d.mime) ?? "",
        status: text(d.status) ?? "queued",
        pageCount: typeof d.page_count === "number" ? d.page_count : 0,
        hasFile: d.has_file === true,
        createdAt: text(d.created_at) ?? "",
        reason: text(d.rejection_reason),
        version: fileVersion(d.sha256),
        ...parseDocumentSource(d),
      },
    ];
  });
}

/** A short tag for the file's bytes, from its SHA-256: it changes when the file is replaced. */
export function fileVersion(sha256: unknown): string {
  return typeof sha256 === "string" ? sha256.slice(0, 12) : "";
}

/** `url` with `?v=version`, so the browser doesn't show a replaced file from its cache. */
export function versioned(url: string, version: string): string {
  return version ? `${url}?v=${encodeURIComponent(version)}` : url;
}

/**
 * Statuses where the pipeline stopped with a reason the user can act on, and what to show when
 * the API sent none (a stage that gave up records only its error type).
 */
const STOPPED_WITH_REASON: Readonly<Record<string, string | null>> = {
  unclear_image: "The photo isn't clear enough to read — replace it with a sharper one",
  not_a_bill: "This doesn't look like a bill",
  password_needed: "Password protected. Enter its password to open it.",
  failed: "Something went wrong while processing — try again or replace the file",
  needs_review: null,
};

/** Whether a document that just moved to `status` has a new reason to load. */
export function hasReason(status: string): boolean {
  return status in STOPPED_WITH_REASON;
}

/** The reason to show under a document, or null: only while it is stopped with one. */
export function shownReason(doc: Pick<RecentDocument, "status" | "reason">): string | null {
  if (!hasReason(doc.status)) return null;
  return doc.reason ?? STOPPED_WITH_REASON[doc.status];
}

/** Statuses whose file the user can replace (S-6.3; same as the API's `REPLACEABLE`). */
const REPLACEABLE: ReadonlySet<string> = new Set([
  "unclear_image",
  "not_a_bill",
  "failed",
  "password_needed",
]);

export function canReplace(status: string): boolean {
  return REPLACEABLE.has(status);
}

export type ChipTone = "neutral" | "info" | "ok" | "warn" | "error";

const STATUS_CHIPS: Record<DocumentStatus, { label: string; tone: ChipTone }> = {
  queued: { label: "Queued", tone: "neutral" },
  preprocessing: { label: "Preparing", tone: "info" },
  quality: { label: "Checking quality", tone: "info" },
  triage: { label: "Classifying", tone: "info" },
  extracting: { label: "Reading", tone: "info" },
  validating: { label: "Checking totals", tone: "info" },
  processed: { label: "Processed", tone: "ok" },
  needs_review: { label: "Needs review", tone: "warn" },
  not_a_bill: { label: "Not a bill", tone: "warn" },
  unclear_image: { label: "Unclear image", tone: "warn" },
  duplicate: { label: "Already uploaded", tone: "neutral" },
  password_needed: { label: "Password needed", tone: "warn" },
  failed: { label: "Failed", tone: "error" },
  merged: { label: "Merged", tone: "neutral" },
  paused: { label: "Paused", tone: "warn" },
  split: { label: "Split", tone: "neutral" },
};

/** The chip for a document status; an unknown status shows as-is. */
export function statusChip(status: string): { label: string; tone: ChipTone } {
  return STATUS_CHIPS[status as DocumentStatus] ?? { label: status, tone: "neutral" };
}

/** Image types every browser can show; HEIC and PDF get an icon instead. */
export const VIEWABLE_IMAGES: ReadonlySet<string> = new Set([
  "image/jpeg",
  "image/png",
  "image/webp",
]);

/** Statuses a document reaches only after preprocessing, which makes every page a JPEG or PNG. */
const PREPROCESSED = new Set([
  "quality",
  "triage",
  "extracting",
  "validating",
  "processed",
  "needs_review",
  "not_a_bill",
  "unclear_image",
  "split",
]);

/** A URL for the document's thumbnail, or null to show an icon. */
export function thumbnailUrl(doc: RecentDocument): string | null {
  const url = unversionedThumbnail(doc);
  return url && versioned(url, doc.version);
}

function unversionedThumbnail(doc: RecentDocument): string | null {
  const id = encodeURIComponent(doc.id);
  // Once preprocessed, page 1 is upright and viewable whatever was uploaded (HEIC too).
  if (doc.pageCount > 0 && PREPROCESSED.has(doc.status)) return `/api/documents/${id}/pages/1`;
  if (!VIEWABLE_IMAGES.has(doc.mime)) return null;
  if (doc.hasFile) return `/api/documents/${id}/file`;
  // A combined document has no single file; its first page is one of its photos.
  if (doc.pageCount > 0) return `/api/documents/${id}/pages/1`;
  return null;
}

/** "4.1 MB → 480 KB" for a photo compressed in the browser (S-16.2), else just its size. */
export function sizeLabel(file: { size: number; originalSize?: number }): string {
  if (file.originalSize === undefined || file.originalSize === file.size) {
    return formatSize(file.size);
  }
  return `${formatSize(file.originalSize)} → ${formatSize(file.size)}`;
}

/** "312 KB", "4.2 MB". */
export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
