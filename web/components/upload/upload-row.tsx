import { CheckCircle2, CircleAlert, Copy, Loader2 } from "lucide-react";
import { cn } from "cn";

import { sizeLabel, type FileOutcome } from "@/lib/upload";

/** One file being uploaded, as the Upload and Scan screens show it. */
export type Row = {
  key: string;
  name: string;
  size: number;
  /** A file that was inside an uploaded ZIP (S-17.1): shown under it, without a size. */
  inArchive?: boolean;
  /** The size before it was compressed in the browser (S-16.2), when it was. */
  originalSize?: number;
  /** 0–1 while the file goes up. */
  progress: number;
  phase: "preparing" | "waiting" | "uploading" | "done";
  outcome?: FileOutcome | "error";
  message?: string;
};

export function UploadRow({ row }: { row: Row }) {
  const percent = Math.round(row.progress * 100);
  const failed = row.outcome === "rejected" || row.outcome === "error";
  return (
    <li
      data-testid="upload-row"
      data-outcome={row.outcome}
      data-in-archive={row.inArchive || undefined}
      className={cn(
        "flex flex-col gap-2 rounded-lg border surface-card p-4",
        row.inArchive && "ml-6 py-2",
      )}
    >
      <div className="flex items-center gap-2 text-sm">
        <RowIcon row={row} />
        <span className="min-w-0 flex-1 truncate font-semibold">{row.name}</span>
        {!row.inArchive && (
          <span className="shrink-0 text-xs text-muted-foreground">{sizeLabel(row)}</span>
        )}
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
          aria-label={`${row.phase === "preparing" ? "Preparing" : "Uploading"} ${row.name}`}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={percent}
          className="h-2 overflow-hidden rounded-full bg-muted"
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
