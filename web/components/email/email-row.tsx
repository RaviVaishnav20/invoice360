"use client";

import { ChevronDown, Lock, MoreHorizontal, Paperclip, RotateCw, Undo2 } from "lucide-react";

import { Button } from "@/components/ui/button";

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  MARKER_LABELS,
  amountText,
  canTick,
  decisionLabel,
  detailText,
  importFailed,
  isSkipped,
  initials,
  kindLabel,
  mainAttachment,
  senderName,
  sentDate,
  type Email,
  type Row,
  type SenderRuleKind,
} from "@/lib/mail-review";
import { cn } from "cn";

/**
 * One line of the review list (S-31.4): who sent it and what about, the quick read's key detail,
 * kind and amount, the attachment (locked when encrypted), and the tick. A group of emails about
 * one order or PNR is one line, led by its best email, with "+N more" to see the rest. S-31.5: a
 * decided row says so, a skipped one (shown only with "Show skipped") can be brought back, and the
 * menu sets a sender rule. REVIEW H3: a row whose import failed says why and can be tried again.
 */
export function EmailRow({
  row,
  expanded,
  onToggleExpand,
  onTick,
  onOpen,
  onSelectSender,
  onRule,
  onBringBack,
  onRetry,
}: {
  row: Row;
  expanded: boolean;
  onToggleExpand: () => void;
  onTick: (ticked: boolean) => void;
  onOpen: (email: Email) => void;
  onSelectSender: () => void;
  onRule: (rule: SenderRuleKind) => void;
  onBringBack: () => void;
  onRetry: () => void;
}) {
  const { lead, others } = row;
  const sender = senderName(lead);
  const skipped = isSkipped(row);
  return (
    <li
      className="border-b last:border-b-0"
      data-testid="email-row"
      data-email-id={lead.id}
      data-ticked={lead.ticked || undefined}
      data-decision={lead.decision ?? undefined}
    >
      <div className="flex items-start gap-1 py-2 pr-1 pl-1 sm:items-center sm:gap-3 sm:pr-2">
        {skipped ? (
          <Button
            variant="ghost"
            size="icon"
            className="size-11 shrink-0 text-muted-foreground"
            onClick={onBringBack}
            aria-label="Bring back"
            title="Bring back"
          >
            <Undo2 aria-hidden />
          </Button>
        ) : importFailed(lead) ? (
          <Button
            variant="ghost"
            size="icon"
            className="size-11 shrink-0 text-muted-foreground"
            onClick={onRetry}
            aria-label="Try again"
            title="Try again"
            data-testid="email-retry"
          >
            <RotateCw aria-hidden />
          </Button>
        ) : (
          <label
            className={cn(
              "flex size-11 shrink-0 items-center justify-center",
              canTick(row) ? "cursor-pointer" : "cursor-not-allowed opacity-50",
            )}
          >
            <input
              type="checkbox"
              className="size-4 accent-primary"
              checked={lead.ticked}
              disabled={!canTick(row)}
              onChange={(e) => onTick(e.target.checked)}
              aria-label={`Select ${lead.subject ?? "email"} from ${sender}`}
            />
          </label>
        )}
        <span
          aria-hidden
          className="mt-1.5 hidden size-8 shrink-0 items-center justify-center rounded-full bg-muted text-xs font-medium text-muted-foreground sm:mt-0 sm:flex"
        >
          {initials(lead)}
        </span>
        <button
          type="button"
          onClick={() => onOpen(lead)}
          className={cn(
            "flex min-w-0 flex-1 flex-col gap-0.5 rounded-md py-1 text-left hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none sm:px-2",
            skipped && "opacity-60",
          )}
        >
          <EmailSummary email={lead} />
        </button>

        <DropdownMenu>
          <DropdownMenuTrigger
            className="flex size-11 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
            aria-label={`More for ${sender}`}
          >
            <MoreHorizontal className="size-4" aria-hidden />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onClick={onSelectSender}>Select all from {sender}</DropdownMenuItem>
            <DropdownMenuItem onClick={() => onOpen(lead)}>Preview</DropdownMenuItem>
            {lead.fromEmail && (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuItem onClick={() => onRule("always_skip")}>
                  Always skip {sender}
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => onRule("always_process")}>
                  Always process {sender}
                </DropdownMenuItem>
              </>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      {others.length > 0 && (
        <div className="pb-2 pl-12 sm:pl-[6.5rem]">
          <button
            type="button"
            onClick={onToggleExpand}
            aria-expanded={expanded}
            className="inline-flex items-center gap-1 rounded-md text-xs text-muted-foreground hover:text-foreground"
          >
            <ChevronDown
              className={cn("size-3.5 transition-transform", expanded && "rotate-180")}
              aria-hidden
            />
            {expanded ? "Hide" : `+${others.length} more about this order`}
          </button>
          {expanded && (
            <ul className="mt-1 flex flex-col border-l pl-3" data-testid="email-group">
              {others.map((email) => (
                <li key={email.id}>
                  <button
                    type="button"
                    onClick={() => onOpen(email)}
                    className="flex w-full min-w-0 flex-col gap-0.5 rounded-md px-2 py-1.5 text-left hover:bg-muted/50"
                  >
                    <EmailSummary email={email} compact />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </li>
  );
}

/** Sender and subject, the detail line, attachment, kind, markers and amount. */
function EmailSummary({ email, compact = false }: { email: Email; compact?: boolean }) {
  const kind = kindLabel(email);
  const amount = amountText(email);
  const attachment = mainAttachment(email);
  const detail = detailText(email);
  const decided = decisionLabel(email);
  return (
    <>
      <span className="flex min-w-0 items-baseline gap-2">
        <span className="min-w-0 flex-1 truncate text-sm">
          <span className="font-medium">{senderName(email)}</span>
          <span className="text-muted-foreground"> · {email.subject ?? "(no subject)"}</span>
        </span>
        {amount && (
          <span
            className="hidden shrink-0 text-sm font-medium tabular-nums sm:inline"
            data-testid="email-amount"
          >
            {amount}
          </span>
        )}
      </span>
      {!compact && importFailed(email) && email.importError && (
        <span
          className="min-w-0 truncate text-xs text-destructive"
          data-testid="email-import-error"
        >
          {email.importError}
        </span>
      )}
      {!compact && (detail || amount) && (
        <span className="flex min-w-0 items-baseline gap-2">
          <span
            className="min-w-0 flex-1 truncate text-xs text-muted-foreground"
            data-testid="email-detail"
          >
            {detail}
          </span>
          {/* Phones: the amount ends this line, leaving the first to the subject. */}
          {amount && (
            <span className="shrink-0 text-sm font-medium tabular-nums sm:hidden">{amount}</span>
          )}
        </span>
      )}
      <span className="flex flex-wrap items-center gap-1.5 text-xs">
        {kind && (
          <span
            className="rounded-full bg-secondary px-2 py-0.5 font-medium text-secondary-foreground"
            data-testid="email-kind"
          >
            {kind}
          </span>
        )}
        {decided && (
          <span
            className={cn(
              "rounded-full border border-dashed px-2 py-0.5",
              importFailed(email)
                ? "border-destructive/50 text-destructive"
                : "text-muted-foreground",
            )}
            title={(importFailed(email) && email.importError) || undefined}
            data-testid="email-decision"
          >
            {decided}
          </span>
        )}
        {email.markers.map((m) => (
          <span
            key={m}
            className="rounded-full border px-2 py-0.5 text-muted-foreground"
            data-testid="email-marker"
          >
            {MARKER_LABELS[m]}
          </span>
        ))}
        {attachment && (
          <span
            className="inline-flex min-w-0 items-center gap-1 text-muted-foreground"
            data-testid="email-attachment"
          >
            {attachment.attachment.encrypted ? (
              <Lock className="size-3 shrink-0" aria-label="Password protected" />
            ) : (
              <Paperclip className="size-3 shrink-0" aria-hidden />
            )}
            <span className="max-w-[12rem] truncate">{attachment.attachment.filename}</span>
            {email.attachments.length > 1 && <span>+{email.attachments.length - 1}</span>}
          </span>
        )}
        {/* The date waits for the preview on phones. */}
        <span className="ml-auto hidden text-muted-foreground sm:inline">
          {sentDate(email.sentAt)}
        </span>
      </span>
    </>
  );
}
