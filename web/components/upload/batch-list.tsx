"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ChevronRight, Loader2, Merge, RotateCcw, Split, Trash2 } from "lucide-react";
import { cn } from "cn";

import { Button } from "@/components/ui/button";
import { DocumentRow } from "@/components/upload/document-row";
import { PartLinks } from "@/components/upload/part-links";
import { CHIP_TONES } from "@/components/upload/status-chip";
import { useDocParam, useRestoreOnReturn } from "@/components/shell/return-place";
import { DocumentPanel } from "@/components/viewer/document-panel";
import { callApi } from "@/lib/api";
import {
  BATCH_LIMIT,
  applyEventToBatches,
  changesMerges,
  changesSplits,
  countChips,
  deleteQuestion,
  documentCount,
  finishedCount,
  DOCUMENTS_SHOWN,
  shownGroups,
  isRunning,
  mergeTargets,
  documentNote,
  parseBatchDetail,
  parseBatchList,
  progressStart,
  retryLabel,
  secondsLeft,
  sourceLabel,
  suggestionQuestion,
  timeLeftLabel,
  type BatchDetail,
  type BatchSummary,
  type MergeSuggestion,
  type ProgressMark,
} from "@/lib/batches";
import { applyStatusEvent, type StatusEvent } from "@/lib/events";
import { timeAgo } from "@/lib/notifications";
import { partsOf } from "@/lib/splits";
import { hasReason, rereadQuestion } from "@/lib/upload";
import { useDocumentEvents } from "@/lib/use-document-events";

/** A document in these can't be split yet: the API only splits finished documents. */
const IN_PIPELINE: ReadonlySet<string> = new Set([
  "paused",
  "queued",
  "preprocessing",
  "quality",
  "triage",
  "extracting",
  "validating",
]);
/** After live changes stop for this long, everything shown loads again to be exact. */
const RECONCILE_MS = 2_000;
/** Calls to load the list again within this long load it once. */
const RELOAD_COALESCE_MS = 250;
const MAX_LIMIT = 100;
/** While a batch runs, the time left is worked out again this often, even with no news. */
const TICK_MS = 15_000;

/**
 * The user's batches, newest first, each with its counts by status (S-14.3). Counts move live
 * from server-sent events; once they stop for a moment, the list loads again so it stays exact.
 * The newest batch, those still running and any new one open to show its documents grouped by status, with the
 * reason each one stopped; a document opens in the side panel, where it can be fixed (S-6.3).
 */
export function BatchList({ refreshKey }: { refreshKey: number }) {
  const [batches, setBatches] = useState<BatchSummary[] | null>(null);
  const [total, setTotal] = useState(0);
  const [limit, setLimit] = useState(BATCH_LIMIT);
  const [error, setError] = useState<string | null>(null);
  const [loadedAt, setLoadedAt] = useState(0);
  const [reloads, setReloads] = useState(0);
  const [details, setDetails] = useState<Record<string, BatchDetail>>({});
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
  // The open document panel lives in the URL, so coming back reopens it (S-34.10).
  const [openId, setOpenId] = useDocParam();
  const [tick, setTick] = useState(0);
  const anyRunning = batches?.some(isRunning) ?? false;
  useEffect(() => {
    if (!anyRunning) return;
    const timer = setInterval(() => setTick(Date.now()), TICK_MS);
    return () => clearInterval(timer);
  }, [anyRunning]);
  const now = Math.max(loadedAt, tick);
  // Loads the list again, once for a burst of calls (e.g. events from a batch not shown yet).
  const pendingReload = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reload = useCallback(() => {
    if (pendingReload.current) return;
    pendingReload.current = setTimeout(() => {
      pendingReload.current = null;
      setReloads((n) => n + 1);
    }, RELOAD_COALESCE_MS);
  }, []);
  useEffect(
    () => () => {
      if (pendingReload.current) clearTimeout(pendingReload.current);
    },
    [],
  );

  // The state as last rendered, for event handlers and loads that finish later.
  const batchesRef = useRef(batches);
  const detailsRef = useRef(details);
  const expandedRef = useRef(expanded);
  useEffect(() => {
    batchesRef.current = batches;
    detailsRef.current = details;
    expandedRef.current = expanded;
  });
  // Batch IDs seen so far; null until the first load.
  const seenRef = useRef<Set<string> | null>(null);

  const loadDetail = useCallback(
    async (id: string) => {
      const result = await callApi<unknown>("GET", `/batches/${encodeURIComponent(id)}`);
      if (!result.ok) {
        if (result.status === 404) reload(); // deleted meanwhile
        return;
      }
      const detail = parseBatchDetail(result.data);
      if (detail) setDetails((current) => ({ ...current, [id]: detail }));
    },
    [reload],
  );

  // Loads the list again once live changes have been quiet for a moment.
  const reconcileTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const scheduleReconcile = useCallback(() => {
    if (reconcileTimer.current) clearTimeout(reconcileTimer.current);
    reconcileTimer.current = setTimeout(reload, RECONCILE_MS);
  }, [reload]);
  useEffect(
    () => () => {
      if (reconcileTimer.current) clearTimeout(reconcileTimer.current);
    },
    [],
  );

  const onStatus = useCallback(
    (event: StatusEvent) => {
      const shown = batchesRef.current;
      if (shown === null) return; // the first load is still running
      if (!applyEventToBatches(shown, event).known || !event.batchId) {
        reload();
        return;
      }
      const batchId = event.batchId;
      setBatches((current) => (current ? applyEventToBatches(current, event).batches : current));
      const detail = detailsRef.current[batchId];
      if (detail) {
        // The event carries only the status: a new document or a reason needs the batch again.
        if (
          !applyStatusEvent(detail.documents, event).known ||
          hasReason(event.toStatus) ||
          changesMerges(event) ||
          changesSplits(event)
        ) {
          void loadDetail(batchId);
        } else {
          setDetails((current) => {
            const d = current[batchId];
            if (!d) return current;
            return {
              ...current,
              [batchId]: { ...d, documents: applyStatusEvent(d.documents, event).docs },
            };
          });
        }
      }
      scheduleReconcile();
    },
    [reload, loadDetail, scheduleReconcile],
  );
  useDocumentEvents(onStatus, reload);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", `/batches?limit=${limit}`).then((result) => {
      if (!live) return;
      if (!result.ok) {
        setError(result.message);
        return;
      }
      const list = parseBatchList(result.data);
      setBatches(list.items);
      setTotal(list.total);
      setError(null);
      setLoadedAt(Date.now());

      // Open the newest batch and those still running on the first load, and every batch that
      // is new since.
      const seen = seenRef.current;
      const fresh =
        seen === null
          ? list.items.filter((b, i) => i === 0 || isRunning(b)).map((b) => b.id)
          : list.items.filter((b) => !seen.has(b.id)).map((b) => b.id);
      seenRef.current = new Set([...(seen ?? []), ...list.items.map((b) => b.id)]);
      const ids = new Set(list.items.map((b) => b.id));
      const open = new Set([...expandedRef.current, ...fresh].filter((id) => ids.has(id)));
      setExpanded(open);
      for (const id of open) void loadDetail(id);
    });
    return () => {
      live = false;
    };
  }, [refreshKey, reloads, limit, loadDetail]);

  // Coming back (S-34.10): the batches that were open, then the scroll.
  const openBatches = useMemo(() => [...expanded].sort(), [expanded]);
  useRestoreOnReturn<string[]>(batches !== null || error !== null, {
    extra: openBatches,
    onRestoreExtra: (ids) => {
      if (!Array.isArray(ids)) return;
      const known = new Set(batchesRef.current?.map((b) => b.id) ?? []);
      const reopen = ids.filter((id) => typeof id === "string" && known.has(id));
      setExpanded((current) => new Set([...current, ...reopen]));
      for (const id of reopen) if (!detailsRef.current[id]) void loadDetail(id);
    },
  });

  function toggle(id: string) {
    const open = new Set(expanded);
    if (open.has(id)) {
      open.delete(id);
    } else {
      open.add(id);
      void loadDetail(id);
    }
    setExpanded(open);
  }

  function removed(id: string) {
    setBatches((current) => current?.filter((b) => b.id !== id) ?? current);
    setDetails((current) => {
      const rest = { ...current };
      delete rest[id];
      return rest;
    });
    setExpanded((current) => new Set([...current].filter((x) => x !== id)));
    reload();
  }

  const liveStatus = openId
    ? Object.values(details)
        .flatMap((d) => d.documents)
        .find((d) => d.id === openId)?.status
    : undefined;

  return (
    <section className="flex flex-col gap-4" aria-labelledby="batches-heading">
      <h2 id="batches-heading" className="section-title">
        Uploads
      </h2>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {batches === null ? (
        !error && <div aria-busy="true" className="h-24 animate-pulse rounded-lg bg-muted" />
      ) : batches.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing uploaded yet</p>
      ) : (
        <ul className="flex flex-col gap-4" aria-label="Uploads">
          {batches.map((batch) => (
            <BatchCard
              key={batch.id}
              batch={batch}
              detail={details[batch.id]}
              open={expanded.has(batch.id)}
              now={now}
              onToggle={() => toggle(batch.id)}
              onOpenDocument={setOpenId}
              onRetried={() => {
                void loadDetail(batch.id);
                reload();
              }}
              onMergesChanged={() => {
                void loadDetail(batch.id);
                reload();
              }}
              onDeleted={() => removed(batch.id)}
            />
          ))}
        </ul>
      )}
      {batches && total > batches.length && limit < MAX_LIMIT && (
        <Button
          type="button"
          variant="outline"
          className="self-start"
          onClick={() => setLimit((n) => Math.min(n + BATCH_LIMIT, MAX_LIMIT))}
        >
          Show older uploads
        </Button>
      )}
      <DocumentPanel
        documentId={openId}
        liveStatus={liveStatus}
        onClose={() => setOpenId(null)}
        onChanged={reload}
        onOpenDocument={setOpenId}
      />
    </section>
  );
}

function BatchCard({
  batch,
  detail,
  open,
  now,
  onToggle,
  onOpenDocument,
  onRetried,
  onMergesChanged,
  onDeleted,
}: {
  batch: BatchSummary;
  detail: BatchDetail | undefined;
  open: boolean;
  now: number;
  onToggle: () => void;
  onOpenDocument: (id: string) => void;
  onRetried: () => void;
  onMergesChanged: () => void;
  onDeleted: () => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  // Long batches show 20 documents, then "Show more" (S-35.8).
  const [shownCount, setShownCount] = useState(DOCUMENTS_SHOWN);
  const finished = finishedCount(batch);
  const running = isRunning(batch);
  const percent = batch.total > 0 ? Math.round((finished / batch.total) * 100) : 100;
  const failed = batch.counts.failed ?? 0;
  const panelId = `batch-${batch.id}`;
  const targets = detail ? mergeTargets(detail.documents) : new Set<string>();

  // Where the pace is measured from: set when the card first shows the batch running, and again
  // when a finished batch starts running again (a retry).
  const [pace, setPace] = useState<{ running: boolean; start: ProgressMark | null }>(() => ({
    running,
    start: running ? progressStart(batch, now, false) : null,
  }));
  if (pace.running !== running) {
    setPace({ running, start: running ? progressStart(batch, now, true) : null });
  }
  const timeLeft = pace.start ? timeLeftLabel(secondsLeft(pace.start, batch, now)) : null;

  async function retry() {
    setBusy("retry");
    setActionError(null);
    const result = await callApi<unknown>("POST", `/batches/${encodeURIComponent(batch.id)}/retry`);
    setBusy(null);
    if (result.ok) onRetried();
    else setActionError(result.message);
  }

  /** Runs one merge action: "merge" or "dismiss" a suggestion, or "split" a document. */
  async function mergeAction(key: string, path: string) {
    setBusy(key);
    setActionError(null);
    const result = await callApi<unknown>("POST", path);
    setBusy(null);
    if (result.ok) onMergesChanged();
    else setActionError(result.message);
  }

  /** Merging or splitting reads the document again: ask first when that replaces corrections. */
  function confirmReread(ids: readonly string[]): boolean {
    const question = rereadQuestion(detail?.documents ?? [], ids);
    return question === null || window.confirm(question);
  }

  function answer(suggestion: MergeSuggestion, action: "merge" | "dismiss") {
    if (action === "merge" && !confirmReread([suggestion.firstId, suggestion.secondId])) return;
    const base = `/batches/${encodeURIComponent(batch.id)}/suggestions`;
    void mergeAction(
      `${action}-${suggestion.id}`,
      `${base}/${encodeURIComponent(suggestion.id)}/${action}`,
    );
  }

  function split(documentId: string) {
    if (!confirmReread([documentId])) return;
    void mergeAction(`split-${documentId}`, `/documents/${encodeURIComponent(documentId)}/split`);
  }

  async function remove() {
    if (!detail || !window.confirm(deleteQuestion(detail))) return;
    setBusy("delete");
    setActionError(null);
    const result = await callApi<unknown>("DELETE", `/batches/${encodeURIComponent(batch.id)}`);
    setBusy(null);
    if (result.ok || result.status === 404) onDeleted();
    else setActionError(result.message);
  }

  return (
    <li
      data-testid="batch"
      data-batch-id={batch.id}
      data-running={running || undefined}
      className="flex flex-col rounded-lg border surface-card"
    >
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        aria-controls={panelId}
        className="flex w-full flex-col gap-2 p-4 text-left hover:bg-muted/50 focus-visible:bg-muted/50 focus-visible:outline-none"
      >
        <span className="flex items-center gap-2">
          <ChevronRight
            className={cn("size-4 shrink-0 transition-transform", open && "rotate-90")}
            aria-hidden
          />
          <span className="flex-1 text-sm font-semibold">
            {timeAgo(batch.createdAt, now) || "Upload"} · {sourceLabel(batch.source)}
          </span>
          <span className="text-xs text-muted-foreground" data-testid="batch-progress-text">
            {running
              ? `${finished} of ${documentCount(batch.total)} done`
              : documentCount(batch.total)}
            {running && timeLeft && <span data-testid="batch-time-left"> · {timeLeft}</span>}
          </span>
          {running && <Loader2 className="size-4 animate-spin text-muted-foreground" aria-hidden />}
        </span>
        {running && (
          <span
            role="progressbar"
            aria-label="Upload progress"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={percent}
            className="h-2 overflow-hidden rounded-full bg-muted"
          >
            <span
              className="block h-full rounded-full bg-primary transition-[width]"
              style={{ width: `${percent}%` }}
            />
          </span>
        )}
      </button>

      <ul className="flex flex-wrap gap-2 px-4 pb-4" aria-label="Documents by status">
        {countChips(batch.counts).map((chip) => (
          <li
            key={chip.status}
            data-testid="batch-count"
            data-status={chip.status}
            className={cn("rounded-full px-2 py-1 label-text", CHIP_TONES[chip.tone])}
          >
            {chip.label} <span className="tabular-nums">{chip.count}</span>
          </li>
        ))}
      </ul>

      {open && (
        <div id={panelId} className="flex flex-col gap-4 border-t p-4">
          {detail === undefined ? (
            <div aria-busy="true" className="h-16 animate-pulse rounded-lg bg-muted" />
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2">
                {failed > 0 && (
                  <Button
                    type="button"
                    variant="outline"
                    disabled={busy !== null}
                    onClick={() => void retry()}
                  >
                    <RotateCcw aria-hidden />
                    {retryLabel(failed)}
                  </Button>
                )}
                <Button
                  type="button"
                  variant="ghost"
                  className="text-destructive"
                  disabled={busy !== null}
                  onClick={() => void remove()}
                >
                  <Trash2 aria-hidden />
                  Delete upload
                </Button>
                {actionError && (
                  <p role="alert" className="text-sm text-destructive">
                    {actionError}
                  </p>
                )}
              </div>
              {detail.suggestions.map((suggestion) => {
                const question = suggestionQuestion(suggestion, detail.documents);
                if (!question) return null;
                return (
                  <div
                    key={suggestion.id}
                    data-testid="merge-suggestion"
                    className="flex flex-wrap items-center gap-2 rounded-lg border border-dashed p-2"
                  >
                    <p className="min-w-0 flex-1 text-sm">{question}</p>
                    <Button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => answer(suggestion, "merge")}
                    >
                      <Merge aria-hidden />
                      Merge
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      disabled={busy !== null}
                      onClick={() => answer(suggestion, "dismiss")}
                    >
                      Keep separate
                    </Button>
                  </div>
                );
              })}
              {shownGroups(detail.documents, shownCount).map((group) => (
                <div
                  key={group.status}
                  className="flex flex-col gap-2"
                  data-testid="status-group"
                  data-status={group.status}
                >
                  <h3 className="field-label">
                    {group.label} · {group.total}
                  </h3>
                  <ul className="flex flex-col divide-y rounded-lg border surface-card">
                    {group.documents.map((doc) => (
                      <DocumentRow
                        key={doc.id}
                        doc={doc}
                        now={now}
                        onOpen={() => onOpenDocument(doc.id)}
                        note={documentNote(doc, detail.documents)}
                        footer={
                          doc.status === "split" && (
                            <PartLinks
                              parts={partsOf(doc.id, detail.documents)}
                              onOpen={onOpenDocument}
                            />
                          )
                        }
                        action={
                          targets.has(doc.id) && (
                            <Button
                              type="button"
                              variant="outline"
                              disabled={busy !== null || IN_PIPELINE.has(doc.status)}
                              onClick={() => split(doc.id)}
                            >
                              <Split aria-hidden />
                              Split
                            </Button>
                          )
                        }
                      />
                    ))}
                  </ul>
                </div>
              ))}
              {detail.documents.length > shownCount && (
                <Button
                  type="button"
                  variant="outline"
                  className="self-start"
                  onClick={() => setShownCount((n) => n + DOCUMENTS_SHOWN)}
                >
                  Show more ({detail.documents.length - shownCount} left)
                </Button>
              )}
              {detail.skipped.length > 0 && (
                <div className="flex flex-col gap-2" data-testid="skipped-files">
                  <h3 className="field-label">Skipped · {detail.skipped.length}</h3>
                  <ul className="flex flex-col divide-y rounded-lg border surface-card">
                    {detail.skipped.map((file, i) => (
                      <li key={i} className="flex flex-col gap-1 px-4 py-2 text-sm">
                        <span className="truncate font-semibold">{file.filename}</span>
                        <span className="text-xs text-muted-foreground">{file.reason}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
        </div>
      )}
    </li>
  );
}
