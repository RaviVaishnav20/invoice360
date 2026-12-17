"use client";

import { useId, useRef, useState, type DragEvent } from "react";
import { CheckCircle2, CircleAlert, Copy, Loader2, UploadCloud } from "lucide-react";
import { cn } from "cn";

import { Button } from "@/components/ui/button";
import {
  ACCEPTED_TYPES,
  ACCEPT_ATTR,
  UPLOAD_CONCURRENCY,
  formatSize,
  precheck,
  precheckCombined,
  resultLabel,
  runPool,
  uploadFiles,
  type FileOutcome,
  type UploadAttempt,
} from "@/lib/upload";
import { useHydrated } from "@/lib/use-hydrated";

type Row = {
  key: string;
  name: string;
  size: number;
  /** 0–1 while the file goes up. */
  progress: number;
  phase: "waiting" | "uploading" | "done";
  outcome?: FileOutcome | "error";
  message?: string;
};

type Item = { key: string; file: File };

let nextKey = 0;

/**
 * Drop area and file picker. Each file goes up as its own request (so each has a real progress
 * bar) and all of them join one batch: the first stored file's reply gives the batch id. With
 * "These are one invoice" ticked, the files go up together as one document.
 */
export function UploadPanel({ onUploaded }: { onUploaded: () => void }) {
  const hydrated = useHydrated();
  const inputRef = useRef<HTMLInputElement>(null);
  const combineId = useId();
  const [combine, setCombine] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [rows, setRows] = useState<Row[]>([]);
  const [busy, setBusy] = useState(0);

  const update = (keys: readonly string[], change: Partial<Row>) =>
    setRows((current) => current.map((r) => (keys.includes(r.key) ? { ...r, ...change } : r)));

  /** Show the reply to one request on the rows of its files, matched by position. */
  function settle(items: readonly Item[], attempt: UploadAttempt) {
    setRows((current) =>
      current.map((row) => {
        const index = items.findIndex((i) => i.key === row.key);
        if (index < 0) return row;
        if (!attempt.ok) {
          return { ...row, phase: "done", outcome: "error", message: attempt.message };
        }
        const result = attempt.data.results[index];
        if (!result) {
          return { ...row, phase: "done", outcome: "error", message: "No reply for this file." };
        }
        return {
          ...row,
          phase: "done",
          progress: 1,
          outcome: result.status,
          message: resultLabel(result),
        };
      }),
    );
  }

  async function send(items: readonly Item[], batchId: string | null, together: boolean) {
    const keys = items.map((i) => i.key);
    update(keys, { phase: "uploading" });
    const attempt = await uploadFiles(
      items.map((i) => i.file),
      { batchId, combine: together },
      (fraction) => update(keys, { progress: fraction }),
    );
    settle(items, attempt);
    return attempt;
  }

  async function start(files: File[]) {
    if (files.length === 0) return;
    const items: Item[] = files.map((file) => ({ key: `f${nextKey++}`, file }));
    setRows((current) => [
      ...items.map(({ key, file }) => ({
        key,
        name: file.name,
        size: file.size,
        progress: 0,
        phase: "waiting" as const,
      })),
      ...current,
    ]);

    // Files over the size limit are refused here, without sending them.
    const refused = new Map<string, string>();
    for (const item of items) {
      const reason = precheck(item.file);
      if (reason) refused.set(item.key, reason);
    }
    for (const [key, reason] of refused) {
      update([key], { phase: "done", outcome: "rejected", message: reason });
    }

    setBusy((n) => n + 1);
    try {
      if (combine && items.length > 1) {
        const why =
          refused.size > 0
            ? "Not uploaded: another file is too large."
            : precheckCombined(items.map((i) => i.file));
        if (why) {
          update(
            items.filter((i) => !refused.has(i.key)).map((i) => i.key),
            { phase: "done", outcome: "rejected", message: why },
          );
          return;
        }
        await send(items, null, true);
      } else {
        const queue = items.filter((i) => !refused.has(i.key));
        // One at a time until a file is stored and the batch exists, then the rest in parallel.
        let batchId: string | null = null;
        let i = 0;
        while (i < queue.length && batchId === null) {
          const attempt = await send([queue[i++]], null, false);
          if (attempt.ok) batchId = attempt.data.batchId;
        }
        await runPool(queue.slice(i), UPLOAD_CONCURRENCY, async (item) => {
          await send([item], batchId, false);
        });
      }
    } finally {
      setBusy((n) => n - 1);
      onUploaded();
    }
  }

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    void start(Array.from(event.dataTransfer.files));
  }

  return (
    <div className="flex flex-col gap-4">
      <div
        data-testid="drop-zone"
        data-dragging={dragging || undefined}
        onDragEnter={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragOver={(e) => {
          e.preventDefault();
          e.dataTransfer.dropEffect = "copy";
        }}
        onDragLeave={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false);
        }}
        onDrop={onDrop}
        className={cn(
          "flex flex-col items-center gap-3 rounded-xl border-2 border-dashed p-8 text-center transition-colors",
          dragging ? "border-primary bg-primary/5" : "border-border",
        )}
      >
        <UploadCloud className="size-10 text-muted-foreground" aria-hidden />
        <div className="flex flex-col gap-1">
          <p className="text-sm font-medium">Drop invoices here</p>
          <p className="text-xs text-muted-foreground">{ACCEPTED_TYPES}, up to 25 MB each</p>
        </div>
        <Button type="button" disabled={!hydrated} onClick={() => inputRef.current?.click()}>
          Choose files
        </Button>
        <input
          ref={inputRef}
          type="file"
          multiple
          accept={ACCEPT_ATTR}
          aria-label="Choose files"
          className="sr-only"
          tabIndex={-1}
          onChange={(e) => {
            const files = Array.from(e.target.files ?? []);
            e.target.value = ""; // so the same file can be picked again
            void start(files);
          }}
        />
      </div>

      <label htmlFor={combineId} className="flex items-start gap-2 text-sm">
        <input
          id={combineId}
          type="checkbox"
          checked={combine}
          onChange={(e) => setCombine(e.target.checked)}
          className="mt-0.5 size-4 accent-primary"
        />
        <span className="flex flex-col">
          <span>These are one invoice</span>
          <span className="text-xs text-muted-foreground">
            Photos dropped together become pages of one document.
          </span>
        </span>
      </label>

      {rows.length > 0 && (
        <ul className="flex flex-col gap-2" aria-label="Uploads" aria-busy={busy > 0}>
          {rows.map((row) => (
            <UploadRow key={row.key} row={row} />
          ))}
        </ul>
      )}
    </div>
  );
}

function UploadRow({ row }: { row: Row }) {
  const percent = Math.round(row.progress * 100);
  const failed = row.outcome === "rejected" || row.outcome === "error";
  return (
    <li
      data-testid="upload-row"
      data-outcome={row.outcome}
      className="flex flex-col gap-1.5 rounded-lg border p-3"
    >
      <div className="flex items-center gap-2 text-sm">
        <RowIcon row={row} />
        <span className="min-w-0 flex-1 truncate font-medium">{row.name}</span>
        <span className="shrink-0 text-xs text-muted-foreground">{formatSize(row.size)}</span>
      </div>
      {row.phase === "done" ? (
        <p
          role={failed ? "alert" : undefined}
          className={cn("text-xs", failed ? "text-destructive" : "text-muted-foreground")}
        >
          {row.message}
        </p>
      ) : (
        <div
          role="progressbar"
          aria-label={`Uploading ${row.name}`}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={percent}
          className="h-1.5 overflow-hidden rounded-full bg-muted"
        >
          <div
            className="h-full rounded-full bg-primary transition-[width]"
            style={{ width: `${percent}%` }}
          />
        </div>
      )}
    </li>
  );
}

function RowIcon({ row }: { row: Row }) {
  const cls = "size-4 shrink-0";
  if (row.phase !== "done") return <Loader2 className={cn(cls, "animate-spin")} aria-hidden />;
  if (row.outcome === "stored")
    return <CheckCircle2 className={cn(cls, "text-green-600")} aria-hidden />;
  if (row.outcome === "duplicate")
    return <Copy className={cn(cls, "text-muted-foreground")} aria-hidden />;
  return <CircleAlert className={cn(cls, "text-destructive")} aria-hidden />;
}
