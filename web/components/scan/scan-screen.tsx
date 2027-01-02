"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { Camera, FolderOpen } from "lucide-react";

import { CaptureTray } from "@/components/scan/capture-tray";
import { InstallPrompt } from "@/components/scan/install-prompt";
import { RecentScans } from "@/components/scan/recent-scans";
import { Button } from "@/components/ui/button";
import { KindPicker, useKindChoice } from "@/components/upload/kind-picker";
import { UploadRow, type Row } from "@/components/upload/upload-row";
import {
  addPage,
  afterSent,
  canBePage,
  movePage,
  parseScanLink,
  removePage,
  retakePage,
  retakeTarget,
  uploadPlan,
  type CapturedPage,
} from "@/lib/capture";
import { compressPhoto } from "@/lib/compress";
import {
  ACCEPTED_TYPES,
  ACCEPT_ATTR,
  precheck,
  resultLabel,
  uploadFiles,
  uploadIntoOneBatch,
  type UploadAttempt,
} from "@/lib/upload";
import { uploadKind } from "@/lib/upload-kind";
import { useHydrated } from "@/lib/use-hydrated";

type Item = { key: string; file: File };

/** What the next camera shot is for: a new page, or in place of a page already taken. */
type Shot = { kind: "add" } | { kind: "retake"; id: string };

let nextKey = 0;

/**
 * The phone's Scan tab. Scan opens the rear camera; each shot joins a strip of pages for one
 * invoice, which can be reordered, deleted or retaken, and Done sends them as one document
 * (S-16.3). Choose files picks photos, PDFs or screenshots and sends each on its own (S-16.2);
 * with "These are one invoice" ticked, the photos picked join the strip instead.
 * Photos are shrunk in the browser first. Recent scans below show how each is getting on; a
 * `?document=…&retake=N` link (a failed quality check's notification) opens that document there,
 * ready to retake page N.
 */
export function ScanScreen() {
  const hydrated = useHydrated();
  const link = parseScanLink(useSearchParams());
  const cameraRef = useRef<HTMLInputElement>(null);
  const pickerRef = useRef<HTMLInputElement>(null);
  const shot = useRef<Shot>({ kind: "add" });
  const [rows, setRows] = useState<Row[]>([]);
  const [busy, setBusy] = useState(0);
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = useCallback(() => setRefreshKey((k) => k + 1), []);

  const [pages, setPages] = useState<CapturedPage[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [preparing, setPreparing] = useState(false);
  const [sending, setSending] = useState(false);
  const [trayError, setTrayError] = useState<string | null>(null);
  const combineId = useId();
  const [combine, setCombine] = useState(false);
  // What the scans and files are (S-34.21), shared with the Upload screen's choice.
  const [kind, setKind] = useKindChoice();

  // Thumbnails are blob URLs: let them go when the screen does.
  const pagesRef = useRef(pages);
  useEffect(() => {
    pagesRef.current = pages;
  });
  useEffect(() => () => pagesRef.current.forEach((p) => URL.revokeObjectURL(p.url)), []);

  const update = (keys: readonly string[], change: Partial<Row>) =>
    setRows((current) => current.map((r) => (keys.includes(r.key) ? { ...r, ...change } : r)));

  function settle(key: string, attempt: UploadAttempt) {
    if (!attempt.ok) {
      update([key], { phase: "done", outcome: "error", message: attempt.message });
      return;
    }
    const result = attempt.data.results[0];
    if (!result) {
      update([key], { phase: "done", outcome: "error", message: "No reply for this file." });
      return;
    }
    update([key], {
      phase: "done",
      progress: 1,
      outcome: result.status,
      message: resultLabel(result),
    });
  }

  async function send(item: Item, batchId: string | null): Promise<UploadAttempt> {
    update([item.key], { phase: "uploading" });
    const attempt = await uploadFiles(
      [item.file],
      { batchId, kind: uploadKind(kind) },
      (fraction) => update([item.key], { progress: fraction }),
    );
    settle(item.key, attempt);
    return attempt;
  }

  function addRow(name: string, size: number, phase: Row["phase"]): string {
    const key = `s${nextKey++}`;
    setRows((current) => [{ key, name, size, progress: 0, phase }, ...current]);
    return key;
  }

  /** Choose files: each file is its own document. */
  async function start(files: File[]) {
    if (files.length === 0) return;
    const keyed = files.map((file) => ({ key: addRow(file.name, file.size, "preparing"), file }));
    setBusy((n) => n + 1);
    try {
      // Shrink the photos first, one at a time: decoding several 12 MP photos at once can run a
      // phone out of memory.
      const ready: Item[] = [];
      for (const { key, file } of keyed) {
        const { file: out, originalSize, compressed } = await compressPhoto(file);
        const reason = precheck(out);
        if (reason) {
          update([key], { phase: "done", outcome: "rejected", message: reason });
          continue;
        }
        update([key], {
          phase: "waiting",
          name: out.name,
          size: out.size,
          originalSize: compressed ? originalSize : undefined,
        });
        ready.push({ key, file: out });
      }
      await uploadIntoOneBatch(ready, send);
    } finally {
      setBusy((n) => n - 1);
      refresh();
    }
  }

  function openCamera(next: Shot) {
    shot.current = next;
    cameraRef.current?.click();
  }

  /**
   * Photos for the strip (camera shots, or photos picked as one invoice): shrink each, then add
   * them, or put the first in place of the page being retaken.
   */
  async function captured(files: readonly File[], target: Shot) {
    if (files.length === 0) return;
    setPreparing(true);
    setTrayError(null);
    try {
      let into = target;
      for (const file of files) {
        // One at a time: decoding several 12 MP photos at once can run a phone out of memory.
        const { file: out, originalSize, compressed } = await compressPhoto(file);
        const page: CapturedPage = {
          id: `p${nextKey++}`,
          file: out,
          url: URL.createObjectURL(out),
          originalSize: compressed ? originalSize : undefined,
        };
        if (into.kind === "retake") {
          const id = into.id;
          const old = pagesRef.current.find((p) => p.id === id);
          if (old) URL.revokeObjectURL(old.url);
          setPages((current) =>
            current.some((p) => p.id === id)
              ? retakePage(current, id, page)
              : addPage(current, page),
          );
          into = { kind: "add" };
        } else {
          setPages((current) => addPage(current, page));
        }
        setSelectedId(page.id);
      }
    } finally {
      setPreparing(false);
    }
  }

  function deletePage(id: string) {
    const old = pages.find((p) => p.id === id);
    if (old) URL.revokeObjectURL(old.url);
    setPages(removePage(pages, id));
    if (selectedId === id) setSelectedId(null);
  }

  /** Done: send the pages as one document (one photo goes as it is). */
  async function done() {
    const plan = uploadPlan(pages);
    if (!plan.ok) {
      setTrayError(plan.message);
      return;
    }
    setTrayError(null);
    setSending(true);
    // The pages going up now; any added while they go stay in the strip for the next Done.
    const sent = pages;
    const size = plan.files.reduce((sum, f) => sum + f.size, 0);
    const key = addRow(plan.name, size, "uploading");
    update([key], { originalSize: plan.originalSize });
    setBusy((n) => n + 1);
    try {
      const attempt = await uploadFiles(
        plan.files,
        { combine: plan.combine, kind: uploadKind(kind) },
        (fraction) => update([key], { progress: fraction }),
      );
      settle(key, attempt);
      if (attempt.ok) {
        sent.forEach((p) => URL.revokeObjectURL(p.url));
        setPages((current) => afterSent(current, sent));
        setSelectedId((current) => (sent.some((p) => p.id === current) ? null : current));
      } else {
        // Keep the pages, so Done can be tried again.
        setTrayError(attempt.message);
      }
    } finally {
      setSending(false);
      setBusy((n) => n - 1);
      refresh();
    }
  }

  function picked(input: HTMLInputElement) {
    const files = Array.from(input.files ?? []);
    input.value = ""; // so the same file can be picked again
    if (!combine) {
      void start(files);
      return;
    }
    // One invoice: its photos join the strip; a PDF can't be a page, so it goes on its own.
    void captured(files.filter(canBePage), { kind: "add" });
    void start(files.filter((f) => !canBePage(f)));
  }

  function shotTaken(input: HTMLInputElement) {
    const file = input.files?.[0];
    input.value = "";
    if (file) void captured([file], shot.current);
  }

  const capturing = pages.length > 0;
  const retake = retakeTarget(pages, selectedId);

  return (
    <div className="flex flex-col gap-6">
      <InstallPrompt />

      <div className="flex flex-col gap-4">
        {capturing ? (
          <CaptureTray
            pages={pages}
            selectedId={selectedId}
            busy={preparing || sending}
            error={trayError}
            onSelect={setSelectedId}
            onMove={(id, overId) => setPages((current) => movePage(current, id, overId))}
            onDelete={deletePage}
            onAddPage={() => openCamera({ kind: "add" })}
            onRetake={() => retake && openCamera({ kind: "retake", id: retake.id })}
            onDone={() => void done()}
          />
        ) : (
          <Button
            type="button"
            disabled={!hydrated || preparing}
            onClick={() => openCamera({ kind: "add" })}
            className="h-auto flex-col gap-2 rounded-2xl py-8 text-base md:h-auto"
          >
            <Camera className="size-10" aria-hidden />
            Scan
          </Button>
        )}
        {preparing && (
          <p role="status" className="text-center text-xs text-muted-foreground">
            Preparing photo…
          </p>
        )}
        <input
          ref={cameraRef}
          data-testid="scan-input"
          type="file"
          accept="image/*"
          capture="environment"
          aria-label="Scan"
          className="sr-only"
          tabIndex={-1}
          onChange={(e) => shotTaken(e.currentTarget)}
        />
        <Button
          type="button"
          variant="outline"
          size="lg"
          disabled={!hydrated}
          onClick={() => pickerRef.current?.click()}
        >
          <FolderOpen aria-hidden />
          Choose files
        </Button>
        <input
          ref={pickerRef}
          data-testid="choose-input"
          type="file"
          multiple
          accept={ACCEPT_ATTR}
          aria-label="Choose files"
          className="sr-only"
          tabIndex={-1}
          onChange={(e) => picked(e.currentTarget)}
        />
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
              Photos you choose become pages of one invoice, with your scans.
            </span>
          </span>
        </label>
        <KindPicker value={kind} onChange={setKind} />
        <p className="text-center text-xs text-muted-foreground">
          Photos, screenshots or PDFs · {ACCEPTED_TYPES}, up to 25 MB each
        </p>
      </div>

      {rows.length > 0 && (
        <ul className="flex flex-col gap-row" aria-label="Uploads" aria-busy={busy > 0}>
          {rows.map((row) => (
            <UploadRow key={row.key} row={row} />
          ))}
        </ul>
      )}

      <RecentScans
        // A new "Retake page N" link (another notification) opens its document afresh. The open
        // panel itself follows the URL's `document` (S-34.10), so opening a scan doesn't reload.
        key={link?.retakePage != null ? `${link.documentId}:${link.retakePage}` : "recent"}
        refreshKey={refreshKey}
        initialOpen={link}
      />
    </div>
  );
}
