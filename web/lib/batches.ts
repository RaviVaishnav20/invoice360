// The Upload tab's batches (S-14.3): `GET /batches`, `GET /batches/{id}`, and live counts.

import type { StatusEvent } from "@/lib/events";
import { parseDocumentSource } from "@/lib/source-email";
import { parseSplitFields, splitNote, type SplitFields } from "@/lib/splits";
import { fileVersion, statusChip, type ChipTone, type RecentDocument } from "@/lib/upload";

export const BATCH_LIMIT = 20;

export type BatchSummary = {
  id: string;
  source: string;
  createdAt: string;
  updatedAt: string;
  total: number;
  /** Status → how many of its documents are in it. */
  counts: Record<string, number>;
};

export type BatchDetail = BatchSummary & {
  documents: RecentDocument[];
  /** Invoices read from its documents: deleting the batch deletes them too. */
  invoiceCount: number;
  /** Files of the batch that were not stored, e.g. a ZIP's unsupported files (S-17.1). */
  skipped: SkippedFile[];
  /** "Merge?" suggestions between its documents (S-17.3). */
  suggestions: MergeSuggestion[];
};

/** Two neighbouring documents of a batch that may be one invoice (S-17.3). */
export type MergeSuggestion = { id: string; firstId: string; secondId: string };

export type SkippedFile = { filename: string; reason: string };

const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);

const record = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};

const count = (value: unknown): number =>
  typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : 0;

function parseCounts(value: unknown): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const [status, n] of Object.entries(record(value))) {
    if (count(n) > 0) counts[status] = count(n);
  }
  return counts;
}

function parseSummary(value: unknown): BatchSummary | null {
  const b = record(value);
  const id = text(b.id);
  if (!id) return null;
  const counts = parseCounts(b.counts);
  return {
    id,
    source: text(b.source_channel) ?? "upload",
    createdAt: text(b.created_at) ?? "",
    updatedAt: text(b.updated_at) ?? text(b.created_at) ?? "",
    total: sumCounts(counts),
    counts,
  };
}

/** `GET /batches` → its batches and how many there are; rows that don't fit are dropped. */
export function parseBatchList(body: unknown): { items: BatchSummary[]; total: number } {
  const b = record(body);
  const items = Array.isArray(b.items)
    ? b.items.flatMap((row: unknown) => {
        const summary = parseSummary(row);
        return summary ? [summary] : [];
      })
    : [];
  return { items, total: Math.max(count(b.total), items.length) };
}

/** Pipeline stages (the API's stage names) as the user reads them. */
const STAGE_LABELS: Readonly<Record<string, string>> = {
  preprocess: "preparing",
  quality: "checking quality",
  triage: "classifying",
  extract: "reading",
  validate: "checking totals",
};

/** Why a document is paused: its user's monthly AI budget is reached (S-33.2). */
export const PAUSED_REASON =
  "Paused: your monthly AI budget is reached. It goes on next month, or when your admin raises it.";

/** Why a failed document stopped, from the stage it failed at. */
export function failedReason(stage: string | null): string {
  const label = stage ? STAGE_LABELS[stage] : undefined;
  return label
    ? `Failed while ${label} — retry, or replace the file`
    : "Something went wrong while processing — retry, or replace the file";
}

/** `GET /batches/{id}` → the batch with its documents, or null when the body isn't one. */
export function parseBatchDetail(body: unknown): BatchDetail | null {
  const summary = parseSummary(body);
  if (!summary) return null;
  const b = record(body);
  const rows: unknown[] = Array.isArray(b.documents) ? b.documents : [];
  const documents = rows.flatMap((row: unknown): RecentDocument[] => {
    const d = record(row);
    const id = text(d.id);
    if (!id) return [];
    const status = text(d.status) ?? "queued";
    return [
      {
        id,
        filename: text(d.original_filename) ?? "Untitled",
        mime: text(d.mime) ?? "",
        status,
        pageCount: count(d.page_count),
        hasFile: d.has_file === true,
        createdAt: text(d.created_at) ?? "",
        reason:
          status === "paused"
            ? PAUSED_REASON
            : (text(d.rejection_reason) ??
              (status === "failed" ? failedReason(text(d.failed_stage)) : null)),
        version: fileVersion(d.sha256),
        mergedInto: text(d.merged_into),
        ...parseSplitFields(d),
        docKind: text(d.doc_kind),
        corrected: d.corrected === true,
        ...parseDocumentSource(d),
      },
    ];
  });
  const skippedRows: unknown[] = Array.isArray(b.skipped) ? b.skipped : [];
  const skipped = skippedRows.flatMap((row: unknown): SkippedFile[] => {
    const filename = text(record(row).filename);
    return filename ? [{ filename, reason: text(record(row).reason) ?? "Not uploaded." }] : [];
  });
  const suggestionRows: unknown[] = Array.isArray(b.suggestions) ? b.suggestions : [];
  const suggestions = suggestionRows.flatMap((row: unknown): MergeSuggestion[] => {
    const s = record(row);
    const [id, firstId, secondId] = [text(s.id), text(s.first_id), text(s.second_id)];
    return id && firstId && secondId ? [{ id, firstId, secondId }] : [];
  });
  return {
    ...summary,
    documents,
    invoiceCount: count(b.invoice_count),
    skipped,
    suggestions,
  };
}

// --- Counts and groups ---

/** Statuses the pipeline is still working on. */
const IN_PROGRESS: ReadonlySet<string> = new Set([
  "queued",
  "preprocessing",
  "quality",
  "triage",
  "extracting",
  "validating",
]);

/** The order statuses are shown in: what needs the user first, then work in progress, then done. */
const STATUS_ORDER: readonly string[] = [
  "failed",
  "password_needed",
  "unclear_image",
  "not_a_bill",
  "needs_review",
  "paused",
  "queued",
  "preprocessing",
  "quality",
  "triage",
  "extracting",
  "validating",
  "processed",
  "split",
  "duplicate",
  "merged",
];

function rank(status: string): number {
  const i = STATUS_ORDER.indexOf(status);
  return i < 0 ? STATUS_ORDER.length : i;
}

export function sumCounts(counts: Record<string, number>): number {
  return Object.values(counts).reduce((a, b) => a + b, 0);
}

/** How many of the batch's documents the pipeline has finished with, either way. */
export function finishedCount(batch: Pick<BatchSummary, "counts">): number {
  return Object.entries(batch.counts)
    .filter(([status]) => !IN_PROGRESS.has(status))
    .reduce((a, [, n]) => a + n, 0);
}

export function isRunning(batch: Pick<BatchSummary, "counts">): boolean {
  return Object.entries(batch.counts).some(([status, n]) => n > 0 && IN_PROGRESS.has(status));
}

export type CountChip = { status: string; label: string; tone: ChipTone; count: number };

/** One chip per status the batch has documents in, in display order. */
export function countChips(counts: Record<string, number>): CountChip[] {
  return Object.entries(counts)
    .filter(([, n]) => n > 0)
    .sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
    .map(([status, n]) => ({ status, count: n, ...statusChip(status) }));
}

export type StatusGroup = { status: string; label: string; documents: RecentDocument[] };

/** The batch's documents grouped by status, in display order; each group keeps upload order. */
export function groupByStatus(documents: readonly RecentDocument[]): StatusGroup[] {
  const groups = new Map<string, RecentDocument[]>();
  for (const doc of documents) {
    const group = groups.get(doc.status);
    if (group) group.push(doc);
    else groups.set(doc.status, [doc]);
  }
  return [...groups.entries()]
    .sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
    .map(([status, docs]) => ({ status, label: statusChip(status).label, documents: docs }));
}

/** How many documents an open batch shows at first, and how many more each "Show more" adds
 * (S-35.8). */
export const DOCUMENTS_SHOWN = 20;

export type ShownGroup = StatusGroup & { total: number };

/**
 * The first `limit` of the batch's documents, grouped as `groupByStatus` does: what needs the user
 * comes first, so it is never hidden behind "Show more". Each group also says how many documents
 * it has in all.
 */
export function shownGroups(documents: readonly RecentDocument[], limit: number): ShownGroup[] {
  let left = Math.max(0, limit);
  const shown: ShownGroup[] = [];
  for (const group of groupByStatus(documents)) {
    if (left === 0) break;
    const docs = group.documents.slice(0, left);
    left -= docs.length;
    shown.push({ ...group, documents: docs, total: group.documents.length });
  }
  return shown;
}

/**
 * `batches` with one status change counted in. `known` is false when the event's batch isn't in
 * the list (a new upload, another tab), so the caller can load the list again.
 */
export function applyEventToBatches(
  batches: BatchSummary[],
  event: StatusEvent,
): { batches: BatchSummary[]; known: boolean } {
  if (!event.batchId || !batches.some((b) => b.id === event.batchId)) {
    return { batches, known: false };
  }
  const next = batches.map((batch) => {
    if (batch.id !== event.batchId) return batch;
    const counts = { ...batch.counts };
    if (event.fromStatus && (counts[event.fromStatus] ?? 0) > 0) {
      counts[event.fromStatus] -= 1;
      if (counts[event.fromStatus] === 0) delete counts[event.fromStatus];
    }
    counts[event.toStatus] = (counts[event.toStatus] ?? 0) + 1;
    return { ...batch, counts, total: sumCounts(counts), updatedAt: event.at || batch.updatedAt };
  });
  return { batches: next, known: true };
}

// --- Time left (S-17.2) ---

/** How far a batch had got at a moment: the start its pace is measured from. */
export type ProgressMark = { at: number; finished: number };

/** A batch created longer ago than this is measured from when the page saw it, not its start. */
const MAX_START_AGE_MS = 60 * 60 * 1000;
/** No estimate until the pace has been measured over this long. */
const MIN_ELAPSED_MS = 5_000;

/**
 * Where to measure a running batch's pace from: its creation, when it is recent and has been
 * running since the page saw it; otherwise this moment (an old batch being retried).
 */
export function progressStart(
  batch: Pick<BatchSummary, "createdAt" | "counts">,
  now: number,
  sawItIdle: boolean,
): ProgressMark {
  const created = Date.parse(batch.createdAt);
  if (
    !sawItIdle &&
    Number.isFinite(created) &&
    created <= now &&
    now - created < MAX_START_AGE_MS
  ) {
    return { at: created, finished: 0 };
  }
  return { at: now, finished: finishedCount(batch) };
}

/** Seconds left at the pace since `start`, or null when there's too little to go on. */
export function secondsLeft(
  start: ProgressMark,
  batch: Pick<BatchSummary, "counts" | "total">,
  now: number,
): number | null {
  const finished = finishedCount(batch);
  const remaining = batch.total - finished;
  const done = finished - start.finished;
  const elapsed = now - start.at;
  if (remaining <= 0 || done <= 0 || elapsed < MIN_ELAPSED_MS) return null;
  return (remaining * elapsed) / done / 1000;
}

/** "About 4 min left", or null with no estimate. */
export function timeLeftLabel(seconds: number | null): string | null {
  if (seconds === null || !Number.isFinite(seconds)) return null;
  if (seconds < 60) return "Less than a minute left";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `About ${minutes} min left`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `About ${hours} h ${rest} min left` : `About ${hours} h left`;
}

// --- Merging (S-17.3) ---

/** Whether moving from or to `status` changes which documents are merged: load the batch again. */
export function changesMerges(event: Pick<StatusEvent, "fromStatus" | "toStatus">): boolean {
  return event.toStatus === "merged" || event.fromStatus === "merged";
}

/** Whether a document was just cut into parts (S-34.11): load the batch again to list them. */
export function changesSplits(event: Pick<StatusEvent, "toStatus">): boolean {
  return event.toStatus === "split";
}

/** IDs of the documents something was merged into: these can be split. */
export function mergeTargets(documents: readonly RecentDocument[]): ReadonlySet<string> {
  return new Set(documents.flatMap((d) => (d.mergedInto ? [d.mergedInto] : [])));
}

/** "Merged into photo-1.jpg", under a merged document; null for any other. */
export function mergedNote(
  doc: Pick<RecentDocument, "status" | "mergedInto">,
  documents: readonly RecentDocument[],
): string | null {
  if (doc.status !== "merged" || !doc.mergedInto) return null;
  const into = documents.find((d) => d.id === doc.mergedInto);
  return into ? `Merged into ${into.filename}` : "Merged into another document";
}

/** The note under a row: where a merged document went (S-17.3), what a split document became or
 * which part of one this is (S-34.11), or that a finished document is a contract, read for its
 * terms (S-21.4), or a travel record, read for its flights (S-34.20): neither counts as spending. */
export function documentNote(
  doc: Pick<RecentDocument, "id" | "status" | "mergedInto" | "docKind" | keyof SplitFields>,
  documents: readonly RecentDocument[],
): string | null {
  const merged = mergedNote(doc, documents);
  if (merged) return merged;
  const split = splitNote(doc, documents);
  if (split) return split;
  if (doc.status !== "processed") return null;
  if (doc.docKind === "contract") return "Contract · not counted as spending";
  if (doc.docKind === "travel_record") return "Travel record · flights added to Travel";
  return null;
}

/** The "Merge?" question for a suggestion, naming its two files; null if either is gone. */
export function suggestionQuestion(
  suggestion: MergeSuggestion,
  documents: readonly RecentDocument[],
): string | null {
  const first = documents.find((d) => d.id === suggestion.firstId);
  const second = documents.find((d) => d.id === suggestion.secondId);
  if (!first || !second) return null;
  return `Merge ${first.filename} and ${second.filename}? They may be one invoice.`;
}

// --- Labels ---

const SOURCES: Readonly<Record<string, string>> = {
  upload: "Upload",
  share: "Shared",
  shortcut: "Shortcut",
  gmail: "Gmail",
};

export function sourceLabel(source: string): string {
  return SOURCES[source] ?? source;
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

export function documentCount(n: number): string {
  return plural(n, "document", "documents");
}

/** The question asked before a batch is deleted, naming what goes with it. */
export function deleteQuestion(batch: Pick<BatchDetail, "total" | "invoiceCount">): string {
  const what =
    batch.invoiceCount > 0
      ? `${documentCount(batch.total)} and ${plural(batch.invoiceCount, "invoice", "invoices")}`
      : documentCount(batch.total);
  return `Delete this upload? This deletes ${what}. It can't be undone.`;
}

/** The label of the retry button. */
export function retryLabel(failed: number): string {
  return failed === 1 ? "Retry failed" : `Retry ${failed} failed`;
}
