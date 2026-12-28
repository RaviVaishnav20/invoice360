"use client";

import { useEffect, useRef, useState } from "react";
import { cn } from "cn";

import { FromLink } from "@/components/shell/back-link";
import { Button, buttonVariants } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { PartLinks } from "@/components/upload/part-links";
import { SourceEmailLines } from "@/components/upload/source-email-lines";
import { StatusChip } from "@/components/upload/status-chip";
import { DocumentViewer } from "@/components/viewer/document-viewer";
import { PasswordPromptForm } from "@/components/viewer/password-prompt";
import { ReceiptMarker } from "@/components/viewer/receipt-marker";
import { callApi, type ApiResult } from "@/lib/api";
import { partOfLabel, splitIntoLabel } from "@/lib/splits";
import { statementHref } from "@/lib/statements";
import { ACCEPT_ATTR, TABLE_ACCEPT_ATTR } from "@/lib/upload";
import { KIND_CHOICES, kindLabel, type KindChoice, type UserKind } from "@/lib/upload-kind";
import {
  canReadAgain,
  contractHref,
  fixesFor,
  keepKindUrl,
  openUrl,
  parseDocumentDetail,
  partLabel,
  processAnywayUrl,
  readAgainAs,
  tryAgainUrl,
  retryPagesUrl,
  skipPagesUrl,
  unreadPagesActions,
  replaceUrl,
  retakeUrl,
  sendFix,
  viewSource,
  type ViewerDocument,
} from "@/lib/viewer";

type Loaded = { id: string; doc: ViewerDocument | null; error: string | null };

/** Photos only: a page of a combined document can't be a PDF. */
const PHOTO_ACCEPT = ".jpg,.jpeg,.png,.webp,.heic,.heif,image/*";

/**
 * A side panel showing the document `documentId`; closed when it is null. `liveStatus`, when
 * given, is the document's latest status, newer than the one loaded with it: the panel loads the
 * document again when it changes, for its reason and pages. A stopped document shows why, with
 * its fixes (S-6.3); `onChanged` is called after one is made. `retakePage`, from a failed quality
 * check's notification, puts the focus on that page's Retake button (S-16.3). `onOpenDocument`
 * opens another document in the panel: the parts of a split document and its original (S-34.11).
 * A photo or page holding several receipts can have them marked here, each cropped into a part
 * (S-34.12).
 */
export function DocumentPanel({
  documentId,
  liveStatus,
  retakePage = null,
  onClose,
  onChanged,
  onOpenDocument,
}: {
  documentId: string | null;
  liveStatus?: string;
  retakePage?: number | null;
  onClose: () => void;
  onChanged?: () => void;
  onOpenDocument?: (id: string) => void;
}) {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [reloads, setReloads] = useState(0);
  // "Mark the receipts" open: the document whose receipts are marked, from the one shown.
  const [marking, setMarking] = useState<{ from: string; on: string } | null>(null);

  useEffect(() => {
    if (!documentId) return;
    let live = true;
    void callApi<unknown>("GET", `/documents/${encodeURIComponent(documentId)}`).then((result) => {
      if (!live) return;
      if (!result.ok) {
        setLoaded({ id: documentId, doc: null, error: result.message });
        return;
      }
      const doc = parseDocumentDetail(result.data);
      setLoaded({ id: documentId, doc, error: doc ? null : "Couldn't open this document." });
    });
    return () => {
      live = false;
    };
  }, [documentId, liveStatus, reloads]);

  // Until the new document arrives, don't show the one opened before.
  const current = loaded?.id === documentId ? loaded : null;
  const doc = current?.doc ?? null;

  const changed = (next: ViewerDocument) => {
    setLoaded({ id: next.id, doc: next, error: null });
    onChanged?.();
  };

  const markingOn = marking && doc && marking.from === doc.id ? marking.on : null;

  const marked = (next: ViewerDocument) => {
    setMarking(null);
    if (next.id === documentId) {
      changed(next);
      return;
    }
    // Marked on a crop's original: the crop may be gone; show the original.
    onChanged?.();
    if (onOpenDocument) onOpenDocument(next.id);
    else setReloads((n) => n + 1);
  };

  return (
    <Sheet open={documentId !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent data-testid="document-panel">
        <div className="flex items-center gap-2 border-b py-3 pr-12 pl-4">
          <SheetTitle className="min-w-0 truncate" data-testid="document-panel-title">
            {doc?.filename ?? "Document"}
          </SheetTitle>
          {doc && <StatusChip status={liveStatus ?? doc.status} />}
        </div>
        <SheetDescription className="sr-only">Preview of the uploaded file</SheetDescription>
        {current?.error ? (
          <p role="alert" className="p-4 text-sm text-destructive">
            {current.error}
          </p>
        ) : doc ? (
          <>
            {/* While it asks for a password, the prompt shows where it came from instead. */}
            {doc.sourceEmail && !doc.password && (
              <div className="border-b px-4 py-2">
                <SourceEmailLines
                  email={doc.sourceEmail}
                  gmailAccount={doc.gmailAccount}
                  withAccount
                  testId="panel-source-email"
                />
              </div>
            )}
            {markingOn ? (
              <ReceiptMarker
                documentId={markingOn}
                onSaved={marked}
                onCancel={() => setMarking(null)}
              />
            ) : (
              <>
                <SplitBar doc={doc} onOpen={onOpenDocument} />
                <ContractBar doc={doc} />
                <StatementBar doc={doc} />
                <KindBar key={`kind:${doc.id}`} doc={doc} onChanged={changed} />
                <FixBar
                  key={`fix:${doc.id}:${doc.version}`}
                  doc={doc}
                  focusRetake={retakePage}
                  onChanged={changed}
                />
                <ReceiptsBar doc={doc} onMark={(on) => setMarking({ from: doc.id, on })} />
                <DocumentViewer
                  key={`view:${doc.id}:${doc.version}`}
                  source={viewSource(doc)}
                  openUrl={openUrl(doc)}
                />
              </>
            )}
          </>
        ) : (
          <div aria-busy="true" className="m-4 flex-1 animate-pulse rounded-lg bg-muted" />
        )}
      </SheetContent>
    </Sheet>
  );
}

/** For a split document: what it became, with a link to each part; for a part: which part it is,
 * with a link back to the original (S-34.11). Links only where the panel can open another
 * document. */
function SplitBar({ doc, onOpen }: { doc: ViewerDocument; onOpen?: (id: string) => void }) {
  if (doc.status === "split") {
    return (
      <div data-testid="split-bar" className="flex flex-col gap-2 border-b px-4 py-3">
        <div className="flex items-center justify-between gap-2">
          <p className="text-sm text-muted-foreground">
            {splitIntoLabel(doc.splitParts.length)}. Each one is read and counted on its own.
          </p>
          {/* A page cut from a longer upload, whose receipts were cropped in turn (S-34.12). */}
          {onOpen && doc.splitFrom && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="shrink-0"
              onClick={() => onOpen(doc.splitFrom!)}
            >
              View original
            </Button>
          )}
        </div>
        {onOpen && <PartLinks parts={doc.splitParts} onOpen={onOpen} />}
      </div>
    );
  }
  if (!doc.splitFrom) return null;
  const original = doc.splitFrom;
  const part = partOfLabel(doc.id, doc.splitParts);
  const crop = doc.splitParts.find((p) => p.id === doc.id)?.box;
  return (
    <div
      data-testid="split-bar"
      className="flex items-center justify-between gap-2 border-b px-4 py-3"
    >
      <p className="min-w-0 text-sm text-muted-foreground">
        {part ?? "A part"} {crop ? "from" : "of"} {doc.splitFromFilename ?? "an upload"}
      </p>
      {onOpen && (
        <Button type="button" size="sm" variant="outline" onClick={() => onOpen(original)}>
          View original
        </Button>
      )}
    </div>
  );
}

/** "Mark the receipts" (S-34.12): on a photo or page whose receipts wait to be marked, once
 * cropped (to mark them again), or on a crop that still holds several (marked on its original). */
function ReceiptsBar({ doc, onMark }: { doc: ViewerDocument; onMark: (on: string) => void }) {
  const on = doc.markReceiptsOn;
  if (!on) return null;
  const waiting = doc.status === "needs_review";
  const note =
    on !== doc.id
      ? "Still several receipts here. Mark them on the photo this was cut from."
      : waiting
        ? null // the fix bar says why
        : "Receipt cut wrong or one missing? Mark them again.";
  return (
    <div
      data-testid="receipts-bar"
      className="flex items-center justify-between gap-2 border-b px-4 py-3"
    >
      {note && <p className="min-w-0 text-sm text-muted-foreground">{note}</p>}
      <Button
        type="button"
        size="sm"
        variant={waiting ? "default" : "outline"}
        className="shrink-0"
        onClick={() => onMark(on)}
      >
        Mark the receipts
      </Button>
    </div>
  );
}

/** For a service contract read from the document: a link to its terms (S-21.4). */
function ContractBar({ doc }: { doc: ViewerDocument }) {
  const href = contractHref(doc);
  if (!href) return null;
  return (
    <div
      data-testid="contract-bar"
      className="flex items-center justify-between gap-2 border-b px-4 py-3"
    >
      <p className="text-sm text-muted-foreground">
        A contract. It isn&apos;t counted as spending.
      </p>
      <FromLink href={href} className={cn(buttonVariants({ variant: "outline", size: "sm" }))}>
        View contract
      </FromLink>
    </div>
  );
}

/** For a bank or card statement: a link to its rows and balance checks (S-25.3), or one per
 * statement when the PDF joins several (S-34.7). */
function StatementBar({ doc }: { doc: ViewerDocument }) {
  const href = statementHref(doc.statementId, doc.status);
  if (!href) return null;
  const review = doc.status === "needs_review";
  // In review for pages that couldn't be read (S-34.31), not always for balances.
  const unbalanced = review && doc.statements.some((part) => part.checkStatus === "failed");
  if (doc.statements.length > 1) {
    return (
      <div data-testid="statement-bar" className="flex flex-col gap-2 border-b px-4 py-3">
        <p className="text-sm text-muted-foreground">
          {doc.statements.length} statements in this PDF.
          {unbalanced && " Some balances don't add up. Check the marked months."}
        </p>
        <ul className="flex flex-wrap gap-2" aria-label="Statements">
          {doc.statements.map((part) => {
            const failed = part.checkStatus === "failed";
            return (
              <li key={part.id}>
                <FromLink
                  href={`/statements/${encodeURIComponent(part.id)}`}
                  className={cn(
                    buttonVariants({ variant: failed ? "default" : "outline", size: "sm" }),
                  )}
                  data-testid="statement-part"
                  aria-label={failed ? `Review ${partLabel(part)}` : `View ${partLabel(part)}`}
                >
                  {partLabel(part)}
                </FromLink>
              </li>
            );
          })}
        </ul>
      </div>
    );
  }
  return (
    <div
      data-testid="statement-bar"
      className="flex items-center justify-between gap-2 border-b px-4 py-3"
    >
      <p className="text-sm text-muted-foreground">
        {unbalanced ? "Some balances don't add up. Check the rows." : "A statement."}
      </p>
      <FromLink
        href={href}
        className={cn(buttonVariants({ variant: review ? "default" : "outline", size: "sm" }))}
      >
        {review ? "Review statement" : "View statement"}
      </FromLink>
    </div>
  );
}

/** What the file was read as (S-34.21), and "Read again as…" once it is finished or stopped. */
function KindBar({
  doc,
  onChanged,
}: {
  doc: ViewerDocument;
  onChanged: (doc: ViewerDocument) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const again = canReadAgain(doc);
  if (!again && !doc.userKind) return null;

  const read = async (choice: KindChoice) => {
    setBusy(true);
    setError(null);
    const result = await readAgainAs(doc.id, choice);
    setBusy(false);
    if (result.ok) onChanged(result.data);
    else setError(result.message);
  };

  const current: KindChoice = doc.userKind ?? "auto";
  return (
    <div data-testid="kind-bar" className="flex flex-col gap-1 border-b px-4 py-3">
      <div className="flex items-center justify-between gap-2">
        <p className="min-w-0 text-sm text-muted-foreground">
          What it is:{" "}
          <span data-testid="kind-bar-kind" className="font-medium text-foreground">
            {kindLabel(doc.userKind)}
          </span>
        </p>
        {again && (
          <DropdownMenu>
            <DropdownMenuTrigger
              disabled={busy}
              data-testid="read-again-as"
              className="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border px-2.5 text-sm hover:bg-muted disabled:opacity-50"
            >
              Read again as…
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuGroup>
                <DropdownMenuLabel>Read it again as</DropdownMenuLabel>
                {KIND_CHOICES.map((c) => (
                  <DropdownMenuItem
                    key={c.value}
                    disabled={busy}
                    data-current={c.value === current || undefined}
                    onClick={() => void read(c.value)}
                  >
                    {c.label}
                    {c.value === current && (
                      <span className="ml-auto pl-3 text-xs text-muted-foreground">Now</span>
                    )}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuGroup>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
      {busy && (
        <p role="status" className="text-xs text-muted-foreground">
          Sending…
        </p>
      )}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}

/** The button that reads a mismatched document as what it looks like. */
function readAsLabel(kind: UserKind): string {
  return kind === "other" ? "It isn't a bill" : `Read as ${kindLabel(kind).toLowerCase()}`;
}

/** The button that keeps what the user said, against what it looks like. */
function keepLabel(kind: UserKind): string {
  return kind === "other" ? "It isn't a bill" : `It is ${KIND_IN_A_SENTENCE[kind]}`;
}

const KIND_IN_A_SENTENCE: Record<UserKind, string> = {
  invoice: "an invoice or receipt",
  statement: "a bank or card statement",
  investment: "an investment statement",
  travel: "a flight or travel document",
  contract: "a contract",
  other: "something else",
};

type Target = { kind: "replace" } | { kind: "retake"; pageNo: number };

/** Why the document stopped, and the ways to fix it: replace, retake a page, process anyway. */
function FixBar({
  doc,
  focusRetake,
  onChanged,
}: {
  doc: ViewerDocument;
  focusRetake: number | null;
  onChanged: (doc: ViewerDocument) => void;
}) {
  const fixes = fixesFor(doc);
  const input = useRef<HTMLInputElement>(null);
  const [target, setTarget] = useState<Target>({ kind: "replace" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Five wrong passwords: only Replace file is left (S-24.3).
  const [triesUsedUp, setTriesUsedUp] = useState(false);
  const prompt = triesUsedUp ? null : fixes.password;

  if (!fixes.reason && !fixes.replace && !fixes.processAnyway && fixes.unreadPages.length === 0)
    return null;
  const unread = fixes.unreadPages.length > 0 ? unreadPagesActions(fixes.unreadPages) : null;

  const run = async (path: string, file?: File) => send(() => sendFix(path, file));

  const send = async (call: () => Promise<ApiResult<ViewerDocument>>) => {
    setBusy(true);
    setError(null);
    const result = await call();
    setBusy(false);
    if (result.ok) onChanged(result.data);
    else setError(result.message);
  };

  const pick = (next: Target) => {
    setTarget(next);
    const el = input.current;
    if (!el) return;
    el.accept = next.kind === "retake" ? PHOTO_ACCEPT : `${ACCEPT_ATTR},${TABLE_ACCEPT_ATTR}`;
    el.value = "";
    el.click();
  };

  const onFile = (file: File | undefined) => {
    if (!file) return;
    const path = target.kind === "retake" ? retakeUrl(doc.id, target.pageNo) : replaceUrl(doc.id);
    void run(path, file);
  };

  return (
    <div data-testid="fix-bar" className="flex flex-col gap-2 border-b px-4 py-3">
      {fixes.reason && (
        <p data-testid="fix-reason" className="text-sm text-amber-700 dark:text-amber-300">
          {fixes.reason}
        </p>
      )}
      {fixes.password && !prompt && doc.sourceEmail && (
        <SourceEmailLines
          email={doc.sourceEmail}
          gmailAccount={doc.gmailAccount}
          withAccount
          testId="panel-source-email"
        />
      )}
      {prompt && (
        <PasswordPromptForm
          documentId={doc.id}
          prompt={prompt}
          sourceEmail={doc.sourceEmail}
          gmailAccount={doc.gmailAccount}
          onOpened={onChanged}
          onTriesUsedUp={() => setTriesUsedUp(true)}
        />
      )}
      {fixes.mismatch && (
        <div className="flex flex-wrap gap-2" data-testid="kind-mismatch">
          <Button
            size="sm"
            disabled={busy}
            onClick={() => void send(() => readAgainAs(doc.id, fixes.mismatch!.looksLike))}
          >
            {readAsLabel(fixes.mismatch.looksLike)}
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => void run(keepKindUrl(doc.id))}
          >
            {keepLabel(fixes.mismatch.said)}
          </Button>
        </div>
      )}
      {unread && (
        <div className="flex flex-wrap gap-2" data-testid="unread-pages">
          <Button size="sm" disabled={busy} onClick={() => void run(retryPagesUrl(doc.id))}>
            {unread.retry}
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => void run(skipPagesUrl(doc.id))}
          >
            {unread.skip}
          </Button>
        </div>
      )}
      {(fixes.replace || fixes.processAnyway) && (
        <div className="flex flex-wrap gap-2">
          {fixes.retakePages.map((pageNo) => (
            <Button
              key={pageNo}
              size="sm"
              disabled={busy}
              // Opened from "Retake page N": one tap away (a browser opens the camera only on a tap).
              autoFocus={pageNo === focusRetake}
              data-linked={pageNo === focusRetake || undefined}
              className={pageNo === focusRetake ? "ring-2 ring-primary ring-offset-2" : undefined}
              onClick={() => pick({ kind: "retake", pageNo })}
            >
              Retake page {pageNo}
            </Button>
          ))}
          {fixes.replace && (
            <Button
              size="sm"
              variant={fixes.retakePages.length > 0 || prompt ? "outline" : "default"}
              disabled={busy}
              onClick={() => pick({ kind: "replace" })}
            >
              Replace file
            </Button>
          )}
          {fixes.tryAgain && (
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => void run(tryAgainUrl(doc.id))}
            >
              Try again
            </Button>
          )}
          {fixes.processAnyway && (
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => void run(processAnywayUrl(doc.id))}
            >
              It is a bill — process anyway
            </Button>
          )}
          <input
            ref={input}
            type="file"
            hidden
            data-testid="fix-file"
            onChange={(e) => onFile(e.target.files?.[0])}
          />
        </div>
      )}
      {busy && (
        <p role="status" className="text-xs text-muted-foreground">
          Sending…
        </p>
      )}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
