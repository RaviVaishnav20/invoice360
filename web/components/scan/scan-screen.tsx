"use client";

import { useCallback, useRef, useState } from "react";
import { Camera, FolderOpen } from "lucide-react";

import { InstallPrompt } from "@/components/scan/install-prompt";
import { RecentScans } from "@/components/scan/recent-scans";
import { Button } from "@/components/ui/button";
import { UploadRow, type Row } from "@/components/upload/upload-row";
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
import { useHydrated } from "@/lib/use-hydrated";

type Item = { key: string; file: File };

let nextKey = 0;

/**
 * The phone's Scan tab (S-16.2): Scan opens the rear camera, Choose files picks photos, PDFs or
 * screenshots. Photos are shrunk in the browser, then go up in the background while the user
 * keeps scanning. Recent scans below show how each is getting on.
 */
export function ScanScreen() {
  const hydrated = useHydrated();
  const cameraRef = useRef<HTMLInputElement>(null);
  const pickerRef = useRef<HTMLInputElement>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [busy, setBusy] = useState(0);
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = useCallback(() => setRefreshKey((k) => k + 1), []);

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
    const attempt = await uploadFiles([item.file], { batchId }, (fraction) =>
      update([item.key], { progress: fraction }),
    );
    settle(item.key, attempt);
    return attempt;
  }

  async function start(files: File[]) {
    if (files.length === 0) return;
    const keyed = files.map((file) => ({ key: `s${nextKey++}`, file }));
    setRows((current) => [
      ...keyed.map(({ key, file }) => ({
        key,
        name: file.name,
        size: file.size,
        progress: 0,
        phase: "preparing" as const,
      })),
      ...current,
    ]);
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

  function picked(input: HTMLInputElement) {
    const files = Array.from(input.files ?? []);
    input.value = ""; // so the same file can be picked again
    void start(files);
  }

  return (
    <div className="flex flex-col gap-6">
      <InstallPrompt />

      <div className="flex flex-col gap-3">
        <Button
          type="button"
          disabled={!hydrated}
          onClick={() => cameraRef.current?.click()}
          className="h-auto flex-col gap-2 rounded-2xl py-8 text-lg"
        >
          <Camera className="size-10" aria-hidden />
          Scan
        </Button>
        <input
          ref={cameraRef}
          data-testid="scan-input"
          type="file"
          accept="image/*"
          capture="environment"
          aria-label="Scan"
          className="sr-only"
          tabIndex={-1}
          onChange={(e) => picked(e.currentTarget)}
        />
        <Button
          type="button"
          variant="outline"
          size="lg"
          disabled={!hydrated}
          onClick={() => pickerRef.current?.click()}
          className="h-12"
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
        <p className="text-center text-xs text-muted-foreground">
          Photos, screenshots or PDFs · {ACCEPTED_TYPES}, up to 25 MB each
        </p>
      </div>

      {rows.length > 0 && (
        <ul className="flex flex-col gap-2" aria-label="Uploads" aria-busy={busy > 0}>
          {rows.map((row) => (
            <UploadRow key={row.key} row={row} />
          ))}
        </ul>
      )}

      <RecentScans refreshKey={refreshKey} />
    </div>
  );
}
