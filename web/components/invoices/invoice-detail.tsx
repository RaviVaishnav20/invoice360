"use client";

import { type ReactNode, type Ref, useEffect, useImperativeHandle, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Pencil, Plus, Trash2 } from "lucide-react";
import { cn } from "cn";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { DisplayCurrencyBadge } from "@/components/invoices/display-currency-badge";
import { InvoiceSummary } from "@/components/invoices/invoice-summary";
import { InvoiceTrip } from "@/components/insights/invoice-trip";
import { PaidWithPicker } from "@/components/invoices/paid-with-picker";
import { PaymentLinks } from "@/components/payments/payment-links";
import { useLeaveGuard } from "@/lib/leave-guard";
import { withFrom } from "@/lib/origin";
import { paidWithLabel } from "@/lib/payments";
import { BackLink, useBackTarget, useOrigin } from "@/components/shell/back-link";
import { useRestoreOnReturn } from "@/components/shell/return-place";
import { useViewAs } from "@/components/shell/view-as";
import { NextToFix } from "@/components/invoices/next-to-fix";
import { StatusChip } from "@/components/upload/status-chip";
import { DocumentViewer } from "@/components/viewer/document-viewer";
import { callApi } from "@/lib/api";
import { buildTree, flatten, parseCategories, type CategoryNode } from "@/lib/categories";
import { formatInvoiceDate, formatRate, formatTotal } from "@/lib/invoices";
import {
  FIELD_LABELS,
  HEADER_FIELDS,
  LINE_FIELDS,
  allProblems,
  backHref,
  categoryBody,
  categorySourceLabel,
  cellProblems,
  deletePath,
  deleteQuestion,
  emptyLine,
  extrasRows,
  formFromDetail,
  isDirty,
  lineCategories,
  lineDetails,
  lineProblems,
  parseInvoiceDetail,
  pathLabel,
  problemsAt,
  readRows,
  sourceEmailLine,
  toEditBody,
  type HeaderField,
  type InvoiceDetail as Detail,
  type InvoiceForm,
  type LineCategory,
  type LineField,
  type Problem,
} from "@/lib/invoice-detail";
import { categoryLabel, linkNote } from "@/lib/invoices";
import { openUrl, parseDocumentDetail, viewSource, type ViewerDocument } from "@/lib/viewer";

const NUMERIC: ReadonlySet<string> = new Set([
  "subtotal",
  "tax_total",
  "discount",
  "shipping",
  "grand_total",
  "qty",
  "unit_price",
  "line_total",
  "tax_rate",
  "tax_amount",
]);

/**
 * One invoice (S-8.2): its document, and next to it the invoice to read first (S-35.7); "Edit"
 * opens the form to fix the extracted values. Saving records each change, runs the checks again
 * and updates the status.
 */
export function InvoiceDetail() {
  const { id: invoiceId } = useParams<{ id: string }>();
  const searchParams = useSearchParams();
  const back = useBackTarget("/invoices", backHref);
  const router = useRouter();
  const from = searchParams.get("from");
  // Fixed here, so "Next to fix" is offered (S-34.10). Kept per invoice: the next one starts again.
  const [fixed, setFixed] = useState<string | null>(null);
  // Back from a statement or invoice opened here: the scroll is put back as the invoice loads.
  useRestoreOnReturn(true);

  return (
    <div className="flex flex-col gap-section">
      <div className="flex flex-wrap items-center gap-2">
        <BackLink target={back} />
        {fixed === invoiceId && <NextToFix currentId={invoiceId} from={from} className="ml-auto" />}
      </div>
      <InvoiceView
        key={invoiceId}
        invoiceId={invoiceId}
        onSaved={(next) => setFixed(next.status === "needs_review" ? null : next.id)}
        onDeleted={() => router.push(back.href)}
      />
    </div>
  );
}

/**
 * The document and the form for one invoice, loaded by id. Used by the detail page and the review
 * queue (S-8.3), which passes `onSaved` to follow the status after a save and `onLoaded` to delete
 * it from its toolbar (S-34.1). An admin viewing as the owner (S-15.2) gets a read-only summary
 * instead, without the document. With `onDeleted` (the detail page), the invoice can be deleted,
 * for example one imported twice. The form asks before unsaved edits are lost (S-35.6);
 * `onDirtyChange` and `editor` let the review queue follow them and save them itself. It opens to
 * read, or ready to edit when it needs review; "Paid with" and the trip come after it (S-35.7).
 */
export function InvoiceView({
  invoiceId,
  onLoaded,
  onSaved,
  onDeleted,
  onDirtyChange,
  editor,
}: {
  invoiceId: string;
  onLoaded?: (detail: Detail) => void;
  onSaved?: (detail: Detail) => void;
  onDeleted?: () => void;
  onDirtyChange?: (dirty: boolean) => void;
  editor?: Ref<InvoiceEditorHandle>;
}) {
  const [detail, setDetail] = useState<Detail | null>(null);
  const [doc, setDoc] = useState<ViewerDocument | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  // Bumped on every save, so the form starts again from the saved values.
  const [version, setVersion] = useState(0);
  const [linksVersion, setLinksVersion] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  // Reading first (S-35.7): "Edit" opens the form. One that needs review opens ready to edit.
  const [editing, setEditing] = useState(false);
  const readOnly = useViewAs() !== null;
  // The latest callback, so a new one from the parent doesn't load the invoice again.
  const onLoadedRef = useRef(onLoaded);
  useEffect(() => {
    onLoadedRef.current = onLoaded;
  });

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", `/invoices/${encodeURIComponent(invoiceId)}`).then(
      async (result) => {
        if (!live) return;
        if (!result.ok) {
          setLoadError(result.message);
          return;
        }
        const parsed = parseInvoiceDetail(result.data);
        if (!parsed) {
          setLoadError("Couldn't open this invoice.");
          return;
        }
        setDetail(parsed);
        setEditing(parsed.status === "needs_review");
        onLoadedRef.current?.(parsed);
        if (readOnly) return; // the document itself isn't spending data
        const docResult = await callApi<unknown>(
          "GET",
          `/documents/${encodeURIComponent(parsed.documentId)}`,
        );
        if (live && docResult.ok) setDoc(parseDocumentDetail(docResult.data));
      },
    );
    return () => {
      live = false;
    };
  }, [invoiceId, readOnly]);

  if (loadError) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {loadError}
      </p>
    );
  }
  if (!detail) return <div aria-busy="true" className="h-96 animate-pulse rounded-lg bg-muted" />;
  if (readOnly) {
    return (
      <div className="flex flex-col gap-4">
        <LinkBanner detail={detail} />
        <InvoiceTrip invoiceId={detail.id} readOnly />
        <InvoiceSummary detail={detail} />
      </div>
    );
  }
  const saved = (next: Detail, message: string) => {
    setDetail(next);
    setVersion((v) => v + 1);
    setNotice(message);
    onSaved?.(next);
  };
  return (
    <div className="flex flex-col gap-section">
      <LinkBanner detail={detail} />
      {detail.status === "duplicate" && (
        <DuplicateBanner detail={detail} onKept={(next) => saved(next, "Counted again.")} />
      )}
      {detail.status !== "duplicate" && detail.possibleDuplicateOf && (
        <SuggestedDuplicateBanner
          detail={detail}
          possibleDuplicateOf={detail.possibleDuplicateOf}
          onAnswered={(next) =>
            saved(next, next.status === "duplicate" ? "Marked as a duplicate." : "Kept.")
          }
        />
      )}
      {/* Phones: heading, document, then the details. From lg: the document on the left, the
          heading and details next to it (S-35.7). */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 lg:grid-rows-[auto_1fr]">
        <InvoiceHeading
          detail={detail}
          notice={editing ? null : notice}
          onEdit={editing ? undefined : () => setEditing(true)}
          className="min-w-0 lg:col-start-2 lg:row-start-1"
        />
        <section
          aria-label="Document"
          className="flex h-[70vh] min-h-96 min-w-0 flex-col overflow-hidden rounded-lg border surface-card lg:sticky lg:top-4 lg:col-start-1 lg:row-span-2 lg:row-start-1 lg:self-start"
        >
          {doc ? (
            <DocumentViewer source={viewSource(doc)} openUrl={openUrl(doc)} />
          ) : (
            <div aria-busy="true" className="m-4 flex-1 animate-pulse rounded-lg bg-muted" />
          )}
        </section>
        <div className="min-w-0 lg:col-start-2 lg:row-start-2">
          {editing ? (
            <InvoiceEditor
              key={`${detail.id}:${version}`}
              detail={detail}
              notice={notice}
              onDirtyChange={onDirtyChange}
              editor={editor}
              onCancel={() => {
                setNotice(null);
                setVersion((v) => v + 1);
                setEditing(false);
              }}
              onCategoryChanged={(lineId, category) =>
                setDetail((d) =>
                  d
                    ? {
                        ...d,
                        lines: d.lines.map((l) => (l.id === lineId ? { ...l, ...category } : l)),
                      }
                    : d,
                )
              }
              onSaved={(next) => {
                // Back to reading, unless it still needs review: then the form stays open.
                setEditing(next.status === "needs_review");
                saved(
                  next,
                  next.validation?.passed === false ? "Saved. Some checks still fail." : "Saved.",
                );
              }}
            />
          ) : (
            <InvoiceReading key={`${detail.id}:${version}`} detail={detail} />
          )}
        </div>
      </div>
      {/* How it was paid and its trip come after the invoice itself (S-35.7). */}
      <section aria-label="Payment and trip" className="flex flex-col gap-section">
        <PaymentLinks
          key={`links:${linksVersion}`}
          side="invoice"
          id={detail.id}
          onChanged={() => {
            // "Paid with" follows the links; the form keeps what is being typed.
            void callApi<unknown>("GET", `/invoices/${encodeURIComponent(detail.id)}`).then(
              (result) => {
                const parsed = result.ok ? parseInvoiceDetail(result.data) : null;
                if (parsed) {
                  setDetail((d) =>
                    d
                      ? { ...d, paidWith: parsed.paidWith, paidAccountId: parsed.paidAccountId }
                      : d,
                  );
                }
              },
            );
          }}
          unlinked={
            <PaidWithPicker
              detail={detail}
              onChanged={(next) => {
                // Matching ran again, so the links may have changed. The form keeps what is typed.
                setDetail((d) =>
                  d ? { ...d, paidWith: next.paidWith, paidAccountId: next.paidAccountId } : d,
                );
                setLinksVersion((v) => v + 1);
              }}
            />
          }
        />
        <InvoiceTrip invoiceId={detail.id} readOnly={false} />
      </section>
      {onDeleted && <DeleteInvoice detail={detail} onDeleted={onDeleted} />}
    </div>
  );
}

/**
 * Deletes the invoice with its document and file, after asking. `cancelled` when the user says no;
 * an invoice already gone counts as deleted. Used by the detail page and the review queue (S-34.1).
 */
export async function deleteInvoice(
  detail: Pick<Detail, "documentId" | "header">,
  onAsked?: () => void,
): Promise<"deleted" | "cancelled" | { error: string }> {
  if (!window.confirm(deleteQuestion(detail))) return "cancelled";
  onAsked?.();
  const result = await callApi<unknown>("DELETE", deletePath(detail));
  if (result.ok || result.status === 404) return "deleted";
  return { error: result.message };
}

function DeleteInvoice({ detail, onDeleted }: { detail: Detail; onDeleted: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function remove() {
    const outcome = await deleteInvoice(detail, () => {
      setBusy(true);
      setError(null);
    });
    if (outcome === "cancelled") return;
    if (outcome === "deleted") {
      onDeleted();
      return;
    }
    setBusy(false);
    setError(outcome.error);
  }

  return (
    <div className="flex flex-col items-end gap-2">
      <Button
        type="button"
        variant="outline"
        className="text-destructive"
        disabled={busy}
        onClick={() => void remove()}
        data-testid="invoice-delete"
      >
        <Trash2 aria-hidden />
        {busy ? "Deleting…" : "Delete invoice"}
      </Button>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}

/**
 * An order screenshot (S-18.1) counts until the invoice of its order arrives, then that invoice
 * replaces it. A payment proof (S-18.2) counts, with no item details, until it is linked to the
 * invoice it paid. Either way, once linked it no longer counts. A booking's document that another
 * one counts for (S-22.2) isn't counted either. A refund (S-22.2) counts as a negative amount,
 * linked to the purchase it refunds when that is found.
 */
function LinkBanner({ detail }: { detail: Detail }) {
  const origin = useOrigin();
  const note = linkNote(detail);
  if (!note) return null;
  const proof = detail.docKind === "payment_proof";
  const refund = detail.docKind === "refund";
  const booking = !proof && !refund && detail.docKind !== "order_screenshot";
  const open = detail.linkedInvoiceId ? (
    <>
      {" "}
      <Link
        href={withFrom(`/invoices/${encodeURIComponent(detail.linkedInvoiceId)}`, origin)}
        className="font-semibold underline underline-offset-2"
        data-testid="link-invoice"
      >
        (open it)
      </Link>
    </>
  ) : null;
  let message: ReactNode;
  if (refund) {
    message = detail.linkedInvoiceId ? (
      <>Refund of a purchase{open}. It reduces your spending.</>
    ) : (
      "Refund. It reduces your spending."
    );
  } else if (detail.countsInTotals) {
    message = proof
      ? "Payment proof with no item details. It counts until the invoice it paid arrives."
      : `${note}. It counts until the invoice of this order arrives.`;
  } else if (booking) {
    message = (
      <>
        Another document of this booking counts instead{open}. This one isn&apos;t counted in your
        spending.
      </>
    );
  } else {
    message = (
      <>
        {proof ? "Payment for an invoice" : note}
        {open}. It isn&apos;t counted in your spending.
      </>
    );
  }
  return (
    <div
      role="status"
      className="rounded-lg border bg-muted/40 px-4 py-4 text-sm"
      data-testid="link-banner"
    >
      <p>{message}</p>
    </div>
  );
}

/**
 * A near-duplicate (S-17.4): the same invoice as one uploaded before, so it isn't counted. "Not a
 * duplicate" counts it again, and the pair is never marked again.
 */
function DuplicateBanner({ detail, onKept }: { detail: Detail; onKept: (next: Detail) => void }) {
  const origin = useOrigin();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const keep = async () => {
    setBusy(true);
    setError(null);
    const result = await callApi<unknown>(
      "POST",
      `/invoices/${encodeURIComponent(detail.id)}/not-duplicate`,
    );
    setBusy(false);
    const next = result.ok ? parseInvoiceDetail(result.data) : null;
    if (!next) {
      setError(result.ok ? "Done, but couldn't show the result. Reload the page." : result.message);
      return;
    }
    onKept(next);
  };

  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-300 bg-amber-50 px-4 py-4 text-sm dark:border-amber-700 dark:bg-amber-950"
      data-testid="duplicate-banner"
    >
      <p className="min-w-0 flex-1">
        Possible duplicate of{" "}
        {detail.duplicateOf ? (
          <Link
            href={withFrom(`/invoices/${encodeURIComponent(detail.duplicateOf)}`, origin)}
            className="font-semibold underline underline-offset-2"
            data-testid="duplicate-original"
          >
            an earlier invoice
          </Link>
        ) : (
          "an invoice that was deleted"
        )}
        . It isn&apos;t counted in your spending.
      </p>
      <Button
        type="button"
        variant="outline"
        disabled={busy}
        onClick={() => void keep()}
        data-testid="not-duplicate"
      >
        {busy ? "Saving…" : "Not a duplicate"}
      </Button>
      {error && (
        <p role="alert" className="w-full text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}

/**
 * A suggested duplicate (S-36.4): same merchant, day and total as an earlier invoice, but nothing
 * else to tell them apart. It still counts until the user answers: "It's a duplicate" stops
 * counting it, "Not a duplicate" keeps it and never asks again.
 */
function SuggestedDuplicateBanner({
  detail,
  possibleDuplicateOf,
  onAnswered,
}: {
  detail: Detail;
  possibleDuplicateOf: string;
  onAnswered: (next: Detail) => void;
}) {
  const origin = useOrigin();
  const [busy, setBusy] = useState<"duplicate" | "not-duplicate" | null>(null);
  const [error, setError] = useState<string | null>(null);

  const answer = async (action: "duplicate" | "not-duplicate") => {
    setBusy(action);
    setError(null);
    const result = await callApi<unknown>(
      "POST",
      `/invoices/${encodeURIComponent(detail.id)}/${action}`,
    );
    setBusy(null);
    const next = result.ok ? parseInvoiceDetail(result.data) : null;
    if (!next) {
      setError(result.ok ? "Done, but couldn't show the result. Reload the page." : result.message);
      return;
    }
    onAnswered(next);
  };

  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-300 bg-amber-50 px-4 py-4 text-sm dark:border-amber-700 dark:bg-amber-950"
      data-testid="suggested-duplicate-banner"
    >
      <p className="min-w-0 flex-1">
        Same shop, day and total as{" "}
        <Link
          href={withFrom(`/invoices/${encodeURIComponent(possibleDuplicateOf)}`, origin)}
          className="font-semibold underline underline-offset-2"
          data-testid="suggested-original"
        >
          an earlier invoice
        </Link>
        . It&apos;s counted until you say it&apos;s a duplicate.
      </p>
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          disabled={busy !== null}
          onClick={() => void answer("duplicate")}
          data-testid="confirm-duplicate"
        >
          {busy === "duplicate" ? "Saving…" : "It's a duplicate"}
        </Button>
        <Button
          type="button"
          variant="outline"
          disabled={busy !== null}
          onClick={() => void answer("not-duplicate")}
          data-testid="not-duplicate"
        >
          {busy === "not-duplicate" ? "Saving…" : "Not a duplicate"}
        </Button>
      </div>
      {error && (
        <p role="alert" className="w-full text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}

const DISCARD_QUESTION = "Discard your changes?";

/** The extras to list under "More details": all but the category, shown in the heading. */
function otherExtras(detail: Detail) {
  return extrasRows(
    Object.fromEntries(Object.entries(detail.extras).filter(([key]) => key !== "category")),
  );
}

/**
 * What the bill is, as saved (S-35.7): merchant, status, total, date and how it was paid. Above
 * the document on a phone, next to it from lg. `onEdit` offers "Edit" while reading.
 */
function InvoiceHeading({
  detail,
  notice,
  onEdit,
  className,
}: {
  detail: Detail;
  notice: string | null;
  onEdit?: () => void;
  className?: string;
}) {
  const paidWith = paidWithLabel(detail.paidWith);
  const category = typeof detail.extras.category === "string" ? detail.extras.category : null;
  const date = detail.header.date ? formatInvoiceDate(detail.header.date) : null;
  return (
    <div className={cn("flex flex-col gap-2", className)} data-testid="invoice-heading">
      <div className="flex items-start gap-2">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <h1 className="min-w-0 truncate page-title" data-testid="invoice-title">
            {detail.header.merchant ?? "Unknown merchant"}
          </h1>
          <StatusChip status={detail.status} />
          {detail.reviewStatus === "reviewed" && (
            <span className="text-xs text-muted-foreground">Reviewed</span>
          )}
          {category && (
            <span className="text-xs text-muted-foreground">{categoryLabel(category)}</span>
          )}
        </div>
        {onEdit && (
          <Button type="button" variant="outline" onClick={onEdit} data-testid="invoice-edit">
            <Pencil aria-hidden />
            Edit
          </Button>
        )}
      </div>
      <p className="text-sm" data-testid="invoice-total">
        <span className="text-base font-semibold tabular-nums">
          {formatTotal(detail.header.grand_total, detail.header.currency, detail.grandTotalAed, {
            currency: detail.displayCurrency,
            amount: detail.grandTotalDisplay,
          })}
        </span>
        {detail.fxRate && detail.header.currency && detail.header.currency !== "AED" && (
          <span className="ml-2 text-xs text-muted-foreground">
            1 {detail.header.currency} = {formatRate(detail.fxRate)} AED
          </span>
        )}
        <span className="ml-2 align-middle">
          <DisplayCurrencyBadge currency={detail.displayCurrency} />
        </span>
      </p>
      {(date || paidWith) && (
        <p className="text-sm text-muted-foreground">
          {date && <span data-testid="invoice-date">{date}</span>}
          {date && paidWith && " · "}
          {paidWith && <span data-testid="invoice-paid-with">Paid with {paidWith}</span>}
        </p>
      )}
      {detail.sourceEmail && (
        <div className="min-w-0 text-sm text-muted-foreground" data-testid="invoice-source-email">
          <p className="truncate">From email · {sourceEmailLine(detail.sourceEmail)}</p>
          {detail.sourceEmail.subject && (
            <p className="truncate" title={detail.sourceEmail.subject}>
              {detail.sourceEmail.subject}
            </p>
          )}
        </div>
      )}
      {notice && (
        <p role="status" className="text-sm text-muted-foreground">
          {notice}
        </p>
      )}
    </div>
  );
}

/**
 * The invoice as saved, with no inputs (S-35.7): its details, then its items, each with what it
 * cost and its category. "Edit" in the heading opens the form.
 */
function InvoiceReading({ detail }: { detail: Detail }) {
  const rows = readRows(detail.header);
  const extras = otherExtras(detail);
  return (
    <div className="flex flex-col gap-4" data-testid="invoice-reading">
      <ProblemList problems={allProblems(detail.validation)} />
      {rows.length > 0 && (
        <dl
          className="grid grid-cols-1 gap-x-6 text-sm sm:grid-cols-2"
          data-testid="invoice-fields"
        >
          {rows.map((row) => (
            <div key={row.field} className="flex justify-between gap-2 border-b py-2">
              <dt className="text-muted-foreground">{row.label}</dt>
              <dd
                className={cn(
                  "min-w-0 text-right [overflow-wrap:anywhere]",
                  NUMERIC.has(row.field) && "tabular-nums",
                )}
              >
                {row.value}
              </dd>
            </div>
          ))}
        </dl>
      )}
      <section aria-labelledby="read-items-title" className="flex flex-col gap-2">
        <h2 id="read-items-title" className="section-title">
          Line items
        </h2>
        <ul className="flex flex-col divide-y rounded-lg border surface-card text-sm">
          {detail.lines.map((line) => {
            const more = lineDetails(line);
            return (
              <li
                key={line.id}
                data-testid="line-item"
                className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-1 p-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,12rem)_auto]"
              >
                <div className="col-start-1 row-start-1 min-w-0">
                  <p className="[overflow-wrap:anywhere]">{line.description ?? "No description"}</p>
                  {more && <p className="text-xs text-muted-foreground">{more}</p>}
                </div>
                <p className="col-span-2 row-start-2 truncate text-xs text-muted-foreground sm:col-span-1 sm:col-start-2 sm:row-start-1 sm:text-sm">
                  {line.category ?? "Uncategorised"}
                </p>
                <p className="col-start-2 row-start-1 text-right font-semibold whitespace-nowrap tabular-nums sm:col-start-3">
                  {line.line_total ?? "—"}
                </p>
              </li>
            );
          })}
          {detail.lines.length === 0 && (
            <li className="px-2 py-4 text-center text-muted-foreground">No line items.</li>
          )}
        </ul>
      </section>
      <Extras rows={extras} />
    </div>
  );
}

function ProblemList({ problems }: { problems: { path: string; message: string }[] }) {
  if (problems.length === 0) return null;
  return (
    <div
      role="alert"
      data-testid="invoice-problems"
      className="rounded-lg border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-100"
    >
      <p className="font-semibold">Check these fields</p>
      <ul className="mt-1 list-disc pl-6">
        {problems.map((p, i) => (
          <li key={`${p.path}:${i}`}>
            {pathLabel(p.path)}: {p.message}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Extras({ rows }: { rows: { label: string; value: string }[] }) {
  if (rows.length === 0) return null;
  return (
    <section aria-labelledby="extras-title" className="flex flex-col gap-1">
      <h2 id="extras-title" className="section-title">
        More details
      </h2>
      <dl
        className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm"
        data-testid="invoice-extras"
      >
        {rows.map((row, i) => (
          <div key={`${row.label}:${i}`} className="contents">
            <dt className="text-muted-foreground">{row.label}</dt>
            <dd className="break-all">{row.value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/** What the review queue can ask of the form: save what is typed; null when it didn't save. */
export type InvoiceEditorHandle = { save: () => Promise<Detail | null> };

function InvoiceEditor({
  detail,
  notice,
  onSaved,
  onCancel,
  onCategoryChanged,
  onDirtyChange,
  editor,
}: {
  detail: Detail;
  notice: string | null;
  onSaved: (detail: Detail) => void;
  /** Back to reading, without the edits (S-35.7). Asks first when there are some. */
  onCancel: () => void;
  /** An item's category saved (it saves at once), so reading shows it after Cancel. */
  onCategoryChanged: (lineId: string, category: LineCategory) => void;
  onDirtyChange?: (dirty: boolean) => void;
  editor?: Ref<InvoiceEditorHandle>;
}) {
  const [saved] = useState<InvoiceForm>(() => formFromDetail(detail));
  const [form, setForm] = useState<InvoiceForm>(saved);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const nextKey = useRef(0);
  // Item categories (S-13.2) save on their own, at once, so they live outside the form.
  const [categories, setCategories] = useState<Record<string, LineCategory>>(() =>
    lineCategories(detail),
  );
  const [savingCategory, setSavingCategory] = useState<string | null>(null);
  const [categoryError, setCategoryError] = useState<string | null>(null);
  const choices = useCategoryChoices();

  const validation = detail.validation;
  const problems = allProblems(validation);
  const dirty = isDirty(form, saved);
  useLeaveGuard(dirty);
  // The latest callback, so a new one from the parent doesn't report again.
  const onDirtyRef = useRef(onDirtyChange);
  useEffect(() => {
    onDirtyRef.current = onDirtyChange;
  });
  useEffect(() => {
    onDirtyRef.current?.(dirty);
  }, [dirty]);
  // A new form (after a save, or another invoice) starts clean.
  useEffect(() => () => onDirtyRef.current?.(false), []);
  const extras = otherExtras(detail);

  const setHeader = (field: HeaderField, value: string) =>
    setForm((f) => ({ ...f, header: { ...f.header, [field]: value } }));
  const setCell = (key: string, field: LineField, value: string) =>
    setForm((f) => ({
      ...f,
      lines: f.lines.map((line) => (line.key === key ? { ...line, [field]: value } : line)),
    }));
  const addLine = () => {
    nextKey.current += 1;
    setForm((f) => ({ ...f, lines: [...f.lines, emptyLine(`new-${nextKey.current}`)] }));
  };
  const removeLine = (key: string) =>
    setForm((f) => ({ ...f, lines: f.lines.filter((line) => line.key !== key) }));

  const setCategory = async (lineId: string, picked: string) => {
    setSavingCategory(lineId);
    setCategoryError(null);
    const result = await callApi<unknown>(
      "PUT",
      `/invoices/${encodeURIComponent(detail.id)}/lines/${encodeURIComponent(lineId)}/category`,
      categoryBody(picked),
    );
    setSavingCategory(null);
    const line = result.ok
      ? parseInvoiceDetail(result.data)?.lines.find((l) => l.id === lineId)
      : undefined;
    if (!line) {
      setCategoryError(
        result.ok ? "Couldn't show the new category. Reload the page." : result.message,
      );
      return;
    }
    const { categoryId, category, categorySource } = line;
    setCategories((c) => ({ ...c, [lineId]: { categoryId, category, categorySource } }));
    onCategoryChanged(lineId, { categoryId, category, categorySource });
  };

  const submit = async (): Promise<Detail | null> => {
    setSaving(true);
    setError(null);
    const result = await callApi<unknown>(
      "PUT",
      `/invoices/${encodeURIComponent(detail.id)}`,
      toEditBody(form),
    );
    setSaving(false);
    if (!result.ok) {
      setError(result.message);
      return null;
    }
    const next = parseInvoiceDetail(result.data);
    if (!next) {
      setError("Saved, but couldn't show the result. Reload the page.");
      return null;
    }
    onSaved(next);
    return next;
  };
  const save = (event: React.FormEvent) => {
    event.preventDefault();
    void submit();
  };
  useImperativeHandle(editor, () => ({ save: submit }));

  return (
    <form onSubmit={save} className="flex flex-col gap-4" data-testid="invoice-form">
      <ProblemList problems={problems} />

      <fieldset className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <legend className="sr-only">Details</legend>
        {HEADER_FIELDS.map((field) => (
          <HeaderInput
            key={field}
            field={field}
            value={form.header[field]}
            problems={problemsAt(validation, field)}
            onChange={(v) => setHeader(field, v)}
          />
        ))}
      </fieldset>

      <section aria-labelledby="line-items-title" className="flex flex-col gap-2">
        <div className="flex items-center justify-between">
          <h2 id="line-items-title" className="section-title">
            Line items
          </h2>
          <Button type="button" variant="outline" onClick={addLine}>
            <Plus className="size-4" aria-hidden />
            Add line
          </Button>
        </div>
        {/* A card per item, so every field fits next to the document and on a phone. */}
        <div className="flex flex-col gap-2">
          {form.lines.map((line, index) => {
            const lineId = line.id;
            return (
              <LineRow
                key={line.key}
                index={index}
                whole={lineProblems(validation, line)}
                cells={Object.fromEntries(
                  LINE_FIELDS.map((f) => [f, cellProblems(validation, line, f)]),
                )}
                values={line}
                onChange={(field, v) => setCell(line.key, field, v)}
                onRemove={() => removeLine(line.key)}
                category={
                  <CategoryPicker
                    label={`Line ${index + 1} category`}
                    choices={choices}
                    value={lineId ? (categories[lineId] ?? null) : null}
                    disabled={!lineId || savingCategory === lineId}
                    onChange={lineId ? (v) => void setCategory(lineId, v) : undefined}
                  />
                }
              />
            );
          })}
          {form.lines.length === 0 && (
            <p className="rounded-lg border px-2 py-4 text-center text-sm text-muted-foreground">
              No line items.
            </p>
          )}
        </div>
        {categoryError && (
          <p role="alert" className="text-sm text-destructive">
            {categoryError}
          </p>
        )}
      </section>

      <Extras rows={extras} />

      <div className="flex items-center gap-2 border-t pt-4">
        <Button type="submit" disabled={!dirty || saving} data-testid="invoice-save">
          {saving ? "Saving…" : "Save"}
        </Button>
        <Button
          type="button"
          variant="ghost"
          disabled={saving}
          onClick={() => {
            if (!dirty || window.confirm(DISCARD_QUESTION)) onCancel();
          }}
          data-testid="invoice-cancel"
        >
          Cancel
        </Button>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        {notice && !dirty && (
          <p role="status" className="text-sm text-muted-foreground">
            {notice}
          </p>
        )}
      </div>
    </form>
  );
}

function Messages({ id, problems }: { id: string; problems: Problem[] }) {
  if (problems.length === 0) return null;
  return (
    <p id={id} className="text-xs text-destructive">
      {problems.map((p) => p.message).join(" ")}
    </p>
  );
}

function HeaderInput({
  field,
  value,
  problems,
  onChange,
}: {
  field: HeaderField;
  value: string;
  problems: Problem[];
  onChange: (value: string) => void;
}) {
  const id = `invoice-${field}`;
  const invalid = problems.length > 0;
  return (
    <div className="flex flex-col gap-field">
      <Label htmlFor={id}>{FIELD_LABELS[field]}</Label>
      <Input
        id={id}
        name={field}
        type={field === "date" ? "date" : "text"}
        inputMode={NUMERIC.has(field) ? "decimal" : undefined}
        value={value}
        aria-invalid={invalid || undefined}
        aria-describedby={invalid ? `${id}-problem` : undefined}
        className={cn(NUMERIC.has(field) && "tabular-nums")}
        onChange={(e) => onChange(e.target.value)}
      />
      <Messages id={`${id}-problem`} problems={problems} />
    </div>
  );
}

function LineRow({
  index,
  whole,
  cells,
  values,
  onChange,
  onRemove,
  category,
}: {
  index: number;
  whole: Problem[];
  cells: Record<string, Problem[]>;
  values: Record<LineField, string>;
  onChange: (field: LineField, value: string) => void;
  onRemove: () => void;
  category: React.ReactNode;
}) {
  const label = `Line ${index + 1}`;
  const all = [...whole, ...Object.values(cells).flat()];
  const input = (field: LineField, className?: string) => {
    const problems = cells[field] ?? [];
    return (
      <Input
        aria-label={`${label} ${FIELD_LABELS[field].toLowerCase()}`}
        value={values[field]}
        inputMode={NUMERIC.has(field) ? "decimal" : undefined}
        aria-invalid={problems.length > 0 || undefined}
        title={problems.map((p) => p.message).join(" ") || undefined}
        className={cn("min-w-0", NUMERIC.has(field) && "text-right tabular-nums", className)}
        onChange={(e) => onChange(field, e.target.value)}
      />
    );
  };
  return (
    <div
      data-testid="line-row"
      className={cn(
        "flex flex-col gap-2 rounded-lg border p-2 surface-card",
        whole.length > 0 &&
          "border-amber-300 bg-amber-50 dark:border-amber-800 dark:bg-amber-950/40",
      )}
    >
      <div className="flex items-center gap-2">
        {input("description", "flex-1")}
        <Button
          type="button"
          size="icon"
          variant="ghost"
          aria-label={`Remove ${label.toLowerCase()}`}
          onClick={onRemove}
        >
          <Trash2 className="size-4" aria-hidden />
        </Button>
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {LINE_FIELDS.filter((f) => f !== "description").map((field) => (
          <div key={field} className="flex min-w-0 flex-col gap-1">
            <span aria-hidden className="text-xs text-muted-foreground">
              {FIELD_LABELS[field]}
            </span>
            {input(field)}
          </div>
        ))}
        <div className="flex min-w-0 flex-col gap-1">
          <span aria-hidden className="text-xs text-muted-foreground">
            Category
          </span>
          {category}
        </div>
      </div>
      <Messages id={`line-${index}-problem`} problems={all} />
    </div>
  );
}

/** The category tree, depth first, for the item pickers (S-13.2). Empty until it loads. */
function useCategoryChoices(): CategoryNode[] {
  const [choices, setChoices] = useState<CategoryNode[]>([]);
  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", "/categories").then((result) => {
      if (live && result.ok) setChoices(flatten(buildTree(parseCategories(result.data))));
    });
    return () => {
      live = false;
    };
  }, []);
  return choices;
}

function CategoryPicker({
  label,
  choices,
  value,
  disabled,
  onChange,
}: {
  label: string;
  choices: CategoryNode[];
  value: LineCategory | null;
  disabled: boolean;
  onChange?: (categoryId: string) => void;
}) {
  if (!onChange) {
    return <p className="py-2 text-xs text-muted-foreground">Save first</p>;
  }
  const current = value?.categoryId ?? "";
  const known = !current || choices.some((c) => c.id === current);
  const note = categorySourceLabel(value?.categorySource ?? null);
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <NativeSelect
        aria-label={label}
        data-testid="line-category"
        value={current}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
      >
        <option value="">No category</option>
        {!known && value?.category && <option value={current}>{value.category}</option>}
        {choices.map((n) => (
          <option key={n.id} value={n.id}>
            {`${"\u00a0\u00a0".repeat(n.depth)}${n.name}`}
          </option>
        ))}
      </NativeSelect>
      {note && <span className="text-xs text-muted-foreground">{note}</span>}
    </div>
  );
}
