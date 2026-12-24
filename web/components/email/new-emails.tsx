"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Check, Eye, EyeOff, Undo2 } from "lucide-react";

import { EmailPreview } from "@/components/email/email-preview";
import { EmailRow } from "@/components/email/email-row";
import { useReviewActions } from "@/components/email/use-review-actions";
import { Button } from "@/components/ui/button";
import { callApi, type ApiResult } from "@/lib/api";
import {
  NEW_FILTERS,
  NEW_POLL_MS,
  POLL_MS,
  SYNC_NEW_PATH,
  SYNC_PATHS,
  allTicked,
  filterCounts,
  filterRows,
  isSkipped,
  parseNew,
  rowsOf,
  selectAllFrom,
  senderOf,
  toProcess,
  toSkip,
  toggleAll,
  visibleRows,
  waitingCount,
  type Email,
  type FilterKey,
} from "@/lib/mail-review";
import { cn } from "cn";

/**
 * "New from Gmail" (S-32.3, architecture §8.4): the bill emails ongoing sync found in every
 * connected account, newest first, with the same quick read, ticks, preview and actions as a
 * search. Decided emails stay listed for a few days. Sync runs every 5 minutes; the list checks
 * again every minute, and every few seconds while a quick read is running.
 */
export function NewEmails({ onCount }: { onCount: (count: number) => void }) {
  const [emails, setEmails] = useState<Email[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [labelPending, setLabelPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<FilterKey>("all");
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
  const [preview, setPreview] = useState<Email | null>(null);
  const [showSkipped, setShowSkipped] = useState(false);

  const show = useCallback((found: ApiResult<unknown>) => {
    if (!found.ok) {
      setError(found.message);
      return;
    }
    const parsed = parseNew(found.data);
    setEmails(parsed.emails);
    setLabelPending(parsed.labelPending);
    setLoaded(true);
  }, []);

  const load = useCallback(async () => {
    show(await callApi<unknown>("GET", SYNC_NEW_PATH));
  }, [show]);

  const { busy, notice, changeTicks, processSelected, skipRest, bringBack, retry, setRule } =
    useReviewActions({ paths: SYNC_PATHS, emails, setEmails, setError, reload: load });

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", SYNC_NEW_PATH).then((found) => {
      if (live) show(found);
    });
    return () => {
      live = false;
    };
  }, [show]);

  // Check again: soon while a quick read runs, else every minute. Not while an action is saving.
  useEffect(() => {
    if (!loaded || busy) return;
    const timer = setTimeout(() => void load(), labelPending ? POLL_MS : NEW_POLL_MS);
    return () => clearTimeout(timer);
  }, [loaded, busy, labelPending, emails, load]);

  const allRows = useMemo(() => rowsOf(emails), [emails]);
  const rows = useMemo(() => visibleRows(allRows, showSkipped), [allRows, showSkipped]);
  const skippedCount = allRows.filter(isSkipped).length;
  const counts = useMemo(() => filterCounts(rows), [rows]);
  const shown = useMemo(() => filterRows(rows, filter), [rows, filter]);
  const waiting = waitingCount(allRows);
  const selected = toProcess(allRows);
  const rest = toSkip(emails);

  useEffect(() => {
    if (loaded) onCount(waiting);
  }, [loaded, waiting, onCount]);

  if (!loaded) {
    return error ? (
      <p role="alert" className="text-sm text-destructive">
        {error}
      </p>
    ) : (
      <p className="text-sm text-muted-foreground">Loading…</p>
    );
  }

  if (allRows.length === 0) {
    return (
      <div className="flex flex-col gap-1 rounded-lg border p-6" data-testid="new-empty">
        <p className="text-sm font-medium">No new bills from Gmail yet</p>
        <p className="text-sm text-muted-foreground">
          New bill emails show up here a few minutes after they arrive.
        </p>
      </div>
    );
  }

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <p className="text-sm text-muted-foreground" data-testid="new-summary">
          {waiting === 0 ? "All caught up" : `${waiting} waiting for you`}
        </p>
        {labelPending && (
          <p className="text-xs text-muted-foreground" role="status">
            Reading what each email is…
          </p>
        )}
        {(skippedCount > 0 || showSkipped) && (
          <Button
            variant="ghost"
            size="sm"
            className="ml-auto"
            aria-pressed={showSkipped}
            onClick={() => setShowSkipped((on) => !on)}
          >
            {showSkipped ? <EyeOff aria-hidden /> : <Eye aria-hidden />}
            {showSkipped ? "Hide skipped" : `Show skipped (${skippedCount})`}
          </Button>
        )}
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      <div
        role="group"
        aria-label="Filter"
        className="-mx-4 flex gap-2 overflow-x-auto px-4 pb-1 sm:mx-0 sm:flex-wrap sm:px-0"
      >
        {NEW_FILTERS.map((f) => (
          <button
            key={f.key}
            type="button"
            aria-pressed={filter === f.key}
            onClick={() => setFilter(f.key)}
            className={cn(
              "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full border px-3 text-sm whitespace-nowrap transition-colors",
              filter === f.key
                ? "border-primary bg-primary text-primary-foreground"
                : "hover:bg-muted",
            )}
          >
            {f.label}
            <span
              className={cn(
                "text-xs tabular-nums",
                filter === f.key ? "text-primary-foreground/80" : "text-muted-foreground",
              )}
            >
              {counts[f.key]}
            </span>
          </button>
        ))}
      </div>
      <div className="flex items-center gap-3 rounded-md bg-muted/50 px-3 py-1.5">
        <p className="flex-1 text-sm" data-testid="selected-count">
          {selected.length} selected
        </p>
        <Button
          variant="ghost"
          size="sm"
          disabled={shown.length === 0}
          onClick={() => void changeTicks(toggleAll(shown))}
        >
          {allTicked(shown) ? "Clear all" : "Select all"}
          {filter !== "all" &&
            ` in ${NEW_FILTERS.find((f) => f.key === filter)?.label.toLowerCase()}`}
        </Button>
      </div>
      {notice && (
        <div
          role="status"
          className="flex items-center gap-3 rounded-md border px-3 py-1.5"
          data-testid="review-notice"
        >
          <p className="min-w-0 flex-1 text-sm break-words">{notice.text}</p>
          {notice.undo && (
            <Button variant="ghost" size="sm" disabled={busy} onClick={() => void notice.undo?.()}>
              <Undo2 aria-hidden />
              Undo
            </Button>
          )}
        </div>
      )}
      {shown.length === 0 ? (
        <p className="py-8 text-center text-sm text-muted-foreground">No emails here.</p>
      ) : (
        <ul className="rounded-lg border" aria-label="Emails">
          {shown.map((row) => (
            <EmailRow
              key={row.lead.id}
              row={row}
              expanded={expanded.has(row.lead.id)}
              onToggleExpand={() =>
                setExpanded((current) => {
                  const next = new Set(current);
                  if (!next.delete(row.lead.id)) next.add(row.lead.id);
                  return next;
                })
              }
              onTick={(ticked) =>
                void changeTicks(
                  ticked
                    ? { ticked: [row.lead.id], unticked: [] }
                    : { ticked: [], unticked: [row.lead.id] },
                )
              }
              onOpen={setPreview}
              onSelectSender={() => void changeTicks(selectAllFrom(rows, senderOf(row.lead)))}
              onRule={(rule) => void setRule(row.lead, rule)}
              onBringBack={() => void bringBack(row)}
              onRetry={() => void retry(row)}
            />
          ))}
        </ul>
      )}
      {/* Above the phone's bottom navigation (3.5rem and the safe area), at the bottom from md up. */}
      <div
        className="sticky bottom-[calc(3.5rem+env(safe-area-inset-bottom))] z-30 -mx-4 flex flex-wrap items-center gap-2 border-t bg-background/95 px-4 py-3 backdrop-blur supports-[backdrop-filter]:bg-background/80 md:bottom-0 md:mx-0 md:px-0"
        data-testid="review-actions"
      >
        <Button
          disabled={busy || selected.length === 0}
          onClick={() => void processSelected(selected)}
        >
          <Check aria-hidden />
          Process {selected.length} selected
        </Button>
        <Button
          variant="outline"
          disabled={busy || rest.length === 0}
          onClick={() => void skipRest(rest)}
        >
          Skip the rest
        </Button>
      </div>
      <EmailPreview email={preview} onClose={() => setPreview(null)} />
    </>
  );
}
