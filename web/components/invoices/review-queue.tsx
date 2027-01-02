"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Check, ChevronDown, ChevronLeft, ChevronRight, RotateCw, Trash2 } from "lucide-react";

import {
  InvoiceView,
  deleteInvoice,
  type InvoiceEditorHandle,
} from "@/components/invoices/invoice-detail";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { callApi } from "@/lib/api";
import type { InvoiceDetail } from "@/lib/invoice-detail";
import { LEAVE_QUESTION } from "@/lib/leave-guard";
import {
  PROVIDERS,
  REVIEW_QUEUE_PATH,
  positionLabel,
  providerLabel,
  queueFromPage,
  step,
  withoutItem,
  type ProviderValue,
  type Queue,
} from "@/lib/review";

/**
 * The review queue (S-8.3): every invoice that needs review, one after another. "Approve as is"
 * accepts the current one; saving it with every check passing does too. Once a field is edited it
 * becomes "Save and approve", which approves only after the save worked, and Previous and Next ask
 * before the edit is lost (S-35.6). "Delete invoice" removes one that isn't wanted, after asking
 * (S-34.1). Admins can read it again with another provider. When the last one leaves, the queue
 * says "All caught up". Not open while viewing as a user.
 */
export function ReviewQueue({ isAdmin }: { isAdmin: boolean }) {
  const [queue, setQueue] = useState<Queue | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // The current invoice as last loaded or saved, for the question asked before deleting it.
  const [loaded, setLoaded] = useState<InvoiceDetail | null>(null);
  // Unsaved edits in the form, and the form itself to save them (S-35.6).
  const [dirty, setDirty] = useState(false);
  const editor = useRef<InvoiceEditorHandle>(null);

  const load = useCallback(async () => {
    const result = await callApi<unknown>("GET", REVIEW_QUEUE_PATH);
    if (!result.ok) {
      setLoadError(result.message);
      return;
    }
    setLoadError(null);
    setQueue(queueFromPage(result.data));
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loading data on mount
    void load();
  }, [load]);

  const current = queue && queue.index >= 0 ? queue.ids[queue.index] : null;
  const currentDetail = loaded && loaded.id === current ? loaded : null;

  /** The current invoice has left the queue: show the next one, or load more when out. */
  const leave = (id: string, message: string) => {
    if (!queue) return;
    const next = withoutItem(queue, id);
    setNotice(message);
    setError(null);
    if (next.ids.length === 0 && next.total > 0) {
      setQueue(null);
      void load();
    } else {
      setQueue(next);
    }
  };

  const approve = async (id: string, message = "Approved.") => {
    setBusy(true);
    setError(null);
    const result = await callApi<unknown>("POST", `/invoices/${encodeURIComponent(id)}/approve`);
    setBusy(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    leave(id, message);
  };

  /** Saves the edits first; approves only when the save worked and it still needs review. */
  const saveAndApprove = async (id: string) => {
    if (!editor.current) return;
    setBusy(true);
    setError(null);
    const saved = await editor.current.save();
    setBusy(false);
    // The form shows why it didn't save; with every check passing, saving already approved it.
    if (!saved || saved.status !== "needs_review") return;
    await approve(id, "Saved and approved.");
  };

  const reprocess = async (id: string, provider: ProviderValue) => {
    setBusy(true);
    setError(null);
    const result = await callApi<unknown>("POST", `/invoices/${encodeURIComponent(id)}/reprocess`, {
      provider,
    });
    setBusy(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    leave(
      id,
      `Reprocessing with ${providerLabel(provider)}. It comes back here if checks still fail.`,
    );
  };

  const remove = async (detail: InvoiceDetail) => {
    const outcome = await deleteInvoice(detail, () => {
      setBusy(true);
      setError(null);
    });
    if (outcome === "cancelled") return;
    setBusy(false);
    if (outcome === "deleted") leave(detail.id, "Deleted.");
    else setError(outcome.error);
  };

  const move = (by: 1 | -1) => {
    if (!queue) return;
    if (dirty && !window.confirm(LEAVE_QUESTION)) return;
    setNotice(null);
    setError(null);
    setQueue(step(queue, by));
  };

  return (
    <div className="flex flex-col gap-section">
      <div className="flex items-center gap-2">
        <Link
          href="/invoices"
          className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
        >
          <ChevronLeft className="size-4" aria-hidden />
          Back to invoices
        </Link>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <h1 className="page-title">Review</h1>
        {queue && current && (
          <span
            className="text-sm text-muted-foreground tabular-nums"
            data-testid="review-position"
          >
            {positionLabel(queue)}
          </span>
        )}
      </div>

      {loadError ? (
        <p role="alert" className="text-sm text-destructive">
          {loadError}
        </p>
      ) : !queue ? (
        <div aria-busy="true" className="h-96 animate-pulse rounded-lg bg-muted" />
      ) : !current ? (
        <div
          data-testid="review-done"
          className="flex flex-col items-center gap-2 rounded-lg border surface-card py-16 text-center"
        >
          <Check className="size-8 text-emerald-600" aria-hidden />
          <p className="section-title">All caught up</p>
          <p className="text-sm text-muted-foreground">Nothing needs review right now.</p>
          <Link href="/invoices" className="mt-2 text-sm underline underline-offset-4">
            Go to invoices
          </Link>
        </div>
      ) : (
        <>
          <div
            className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/30 p-2"
            data-testid="review-toolbar"
          >
            <Button
              type="button"
              variant="outline"
              disabled={busy || queue.index <= 0}
              onClick={() => move(-1)}
            >
              <ChevronLeft className="size-4" aria-hidden />
              Previous
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={busy || queue.index >= queue.ids.length - 1}
              onClick={() => move(1)}
            >
              Next
              <ChevronRight className="size-4" aria-hidden />
            </Button>
            <div className="ml-auto flex flex-wrap items-center gap-2">
              {isAdmin && (
                <DropdownMenu>
                  <DropdownMenuTrigger
                    disabled={busy}
                    data-testid="review-reprocess"
                    className="inline-flex h-10 md:h-8 items-center gap-1 rounded-md border px-2 text-sm hover:bg-muted disabled:opacity-50"
                  >
                    <RotateCw className="size-4" aria-hidden />
                    Reprocess with…
                    <ChevronDown className="size-4" aria-hidden />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuGroup>
                      <DropdownMenuLabel>Read it again with</DropdownMenuLabel>
                      {PROVIDERS.map((p) => (
                        <DropdownMenuItem
                          key={p.value}
                          onClick={() => void reprocess(current, p.value)}
                        >
                          {p.label}
                        </DropdownMenuItem>
                      ))}
                    </DropdownMenuGroup>
                  </DropdownMenuContent>
                </DropdownMenu>
              )}
              <Button
                type="button"
                variant="outline"
                className="text-destructive"
                disabled={busy || !currentDetail}
                data-testid="review-delete"
                onClick={() => currentDetail && void remove(currentDetail)}
              >
                <Trash2 className="size-4" aria-hidden />
                Delete invoice
              </Button>
              <Button
                type="button"
                disabled={busy}
                data-testid="review-approve"
                onClick={() => void (dirty ? saveAndApprove(current) : approve(current))}
              >
                <Check className="size-4" aria-hidden />
                {dirty ? "Save and approve" : "Approve as is"}
              </Button>
            </div>
          </div>
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          {notice && !error && (
            <p role="status" className="text-sm text-muted-foreground">
              {notice}
            </p>
          )}
          <InvoiceView
            key={current}
            invoiceId={current}
            onLoaded={setLoaded}
            onDirtyChange={setDirty}
            editor={editor}
            onSaved={(detail) => {
              setLoaded(detail);
              if (detail.status !== "needs_review") leave(current, "Saved. Every check passes.");
            }}
          />
        </>
      )}
    </div>
  );
}
