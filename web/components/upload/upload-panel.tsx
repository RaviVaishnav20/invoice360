"use client";

import { useId, useRef, useState, type DragEvent } from "react";
import { FolderOpen, UploadCloud } from "lucide-react";
import { cn } from "cn";

import { Button } from "@/components/ui/button";
import { KindPicker, useKindChoice } from "@/components/upload/kind-picker";
import { UploadRow, type Row } from "@/components/upload/upload-row";
import { fromDrop, fromInput, type Picked } from "@/lib/folder";
import {
  ACCEPTED_TYPES,
  STATEMENT_TYPES,
  UPLOAD_ACCEPT_ATTR,
  archiveSummary,
  precheckCombined,
  precheckUpload,
  resultLabel,
  uploadFiles,
  uploadIntoOneBatch,
  type FileResult,
  type UploadAttempt,
} from "@/lib/upload";
import { uploadKind } from "@/lib/upload-kind";
import { useHydrated } from "@/lib/use-hydrated";

type Item = { key: string; file: File; name: string };

// Lets the folder picker through React's attribute types (`webkitdirectory` isn't in them).
const FOLDER_PICKER = { webkitdirectory: "", directory: "" } as Record<string, string>;

let nextKey = 0;

/**
 * Drop area and file picker. Each file goes up as its own request (so each has a real progress
 * bar) and all of them join one batch: the first stored file's reply gives the batch id. With
 * "These are one invoice" ticked, the files go up together as one document. A folder's files go up
 * the same way; a ZIP goes up as one request and its reply lists each file in it (S-17.1). "What is
 * it?" says what every file of the batch is (S-34.21).
 */
export function UploadPanel({ onUploaded }: { onUploaded: () => void }) {
  const hydrated = useHydrated();
  const inputRef = useRef<HTMLInputElement>(null);
  const folderRef = useRef<HTMLInputElement>(null);
  const combineId = useId();
  const [combine, setCombine] = useState(false);
  const [kind, setKind] = useKindChoice();
  const [dragging, setDragging] = useState(false);
  const [rows, setRows] = useState<Row[]>([]);
  const [busy, setBusy] = useState(0);

  const update = (keys: readonly string[], change: Partial<Row>) =>
    setRows((current) => current.map((r) => (keys.includes(r.key) ? { ...r, ...change } : r)));

  /** Show the reply to one request on the rows of its files, matched by position. */
  function settle(items: readonly Item[], attempt: UploadAttempt) {
    const unpacked = attempt.ok ? attempt.data.results.filter((r) => r.archive) : [];
    if (items.length === 1 && unpacked.length > 0) {
      settleZip(items[0], unpacked);
      return;
    }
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

  /** A ZIP's row shows a summary, with a row under it for each file that was in it. */
  function settleZip(item: Item, results: readonly FileResult[]) {
    const outcome = results.some((r) => r.status === "stored")
      ? "stored"
      : results.some((r) => r.status === "duplicate")
        ? "duplicate"
        : "rejected";
    setRows((current) =>
      current.flatMap((row) => {
        if (row.key !== item.key) return [row];
        const children: Row[] = results.map((r, i) => ({
          key: `${item.key}-${i}`,
          name: r.filename,
          size: 0,
          inArchive: true,
          progress: 1,
          phase: "done",
          outcome: r.status,
          message: resultLabel(r),
        }));
        const summary: Row = {
          ...row,
          phase: "done",
          progress: 1,
          outcome,
          message: archiveSummary(results),
        };
        return [summary, ...children];
      }),
    );
  }

  async function send(items: readonly Item[], batchId: string | null, together: boolean) {
    const keys = items.map((i) => i.key);
    update(keys, { phase: "uploading" });
    const attempt = await uploadFiles(
      items.map((i) => i.file),
      { batchId, combine: together, kind: uploadKind(kind) },
      (fraction) => update(keys, { progress: fraction }),
    );
    settle(items, attempt);
    return attempt;
  }

  async function start(files: Picked[]) {
    if (files.length === 0) return;
    const items: Item[] = files.map(({ file, name }) => ({ key: `f${nextKey++}`, file, name }));
    setRows((current) => [
      ...items.map(({ key, file, name }) => ({
        key,
        name,
        size: file.size,
        progress: 0,
        phase: "waiting" as const,
      })),
      ...current,
    ]);

    // Files over the size limit are refused here, without sending them.
    const refused = new Map<string, string>();
    for (const item of items) {
      const reason = precheckUpload(item.file);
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
        await uploadIntoOneBatch(queue, (item, batchId) => send([item], batchId, false));
      }
    } finally {
      setBusy((n) => n - 1);
      onUploaded();
    }
  }

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    void fromDrop(event.dataTransfer).then(start);
  }

  return (
    <div className="flex flex-col gap-4">
      <KindPicker value={kind} onChange={setKind} />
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
          "flex flex-col items-center gap-2 rounded-xl border-2 border-dashed p-8 text-center transition-colors",
          dragging ? "border-primary bg-primary/5" : "border-border",
        )}
      >
        <UploadCloud className="size-10 text-muted-foreground" aria-hidden />
        <div className="flex flex-col gap-1">
          <p className="text-sm font-semibold">Drop invoices, a folder or a ZIP here</p>
          <p className="text-xs text-muted-foreground">
            {ACCEPTED_TYPES}, up to 25 MB each · ZIP up to 99 MB
          </p>
          <p className="text-xs text-muted-foreground">
            Bank and card statements also as {STATEMENT_TYPES}
          </p>
        </div>
        <div className="flex flex-wrap justify-center gap-2">
          <Button type="button" disabled={!hydrated} onClick={() => inputRef.current?.click()}>
            Choose files
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={!hydrated}
            onClick={() => folderRef.current?.click()}
          >
            <FolderOpen aria-hidden />
            Choose folder
          </Button>
        </div>
        <input
          ref={inputRef}
          type="file"
          multiple
          accept={UPLOAD_ACCEPT_ATTR}
          aria-label="Choose files"
          className="sr-only"
          tabIndex={-1}
          onChange={(e) => {
            const files = fromInput(Array.from(e.target.files ?? []));
            e.target.value = ""; // so the same file can be picked again
            void start(files);
          }}
        />
        <input
          ref={folderRef}
          type="file"
          multiple
          {...FOLDER_PICKER}
          aria-label="Choose folder"
          className="sr-only"
          tabIndex={-1}
          onChange={(e) => {
            const files = fromInput(Array.from(e.target.files ?? []));
            e.target.value = "";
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
          className="mt-1 size-4 accent-primary"
        />
        <span className="flex flex-col">
          <span>These are one invoice</span>
          <span className="text-xs text-muted-foreground">
            Photos dropped together become pages of one document.
          </span>
        </span>
      </label>

      {rows.length > 0 && (
        <ul className="flex flex-col gap-row" aria-label="Uploads" aria-busy={busy > 0}>
          {rows.map((row) => (
            <UploadRow key={row.key} row={row} />
          ))}
        </ul>
      )}
    </div>
  );
}
