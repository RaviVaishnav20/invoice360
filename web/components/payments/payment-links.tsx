"use client";

import { useEffect, useState, type ReactNode } from "react";
import { Link2, Pencil, Search } from "lucide-react";

import { FromLink } from "@/components/shell/back-link";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { callApi } from "@/lib/api";
import { formatMoney } from "@/lib/invoices";
import {
  LINKS_PATH,
  amountBody,
  amountError,
  candidatesPath,
  invoiceAmount,
  invoiceTitle,
  leftLabel,
  linkBody,
  linkPath,
  matchLabel,
  parseCandidates,
  parsePayments,
  paymentsHeading,
  paymentsPath,
  settled,
  txnAmount,
  txnTitle,
  type Candidate,
  type PaymentLink,
  type Payments,
  type Side,
} from "@/lib/payments";

const SEARCH_DELAY_MS = 250;

/**
 * The payment links of one invoice or one transaction (S-28.2): what it is linked to and how much
 * of the payment each link takes, the engine's suggestions to accept or reject, and a search to
 * link by hand. Used on the invoice detail and under a statement row. Never shown during
 * view-as: the admin never sees transactions.
 */
export function PaymentLinks({
  side,
  id,
  onChanged,
  unlinked,
}: {
  side: Side;
  id: string;
  /** Called after a change, so the screen around it can refresh. */
  onChanged?: () => void;
  /** Shown while nothing is linked: the invoice's "Paid with" account (S-34.9). */
  unlinked?: ReactNode;
}) {
  const [payments, setPayments] = useState<Payments | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [searching, setSearching] = useState(false);

  // Bumped after every change, so the links load again.
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", paymentsPath(side, id)).then((result) => {
      if (!live) return;
      if (result.ok) setPayments(parsePayments(side, result.data));
      else setError(result.message);
    });
    return () => {
      live = false;
    };
  }, [side, id, version]);

  async function change(
    method: "POST" | "PATCH" | "DELETE",
    path: string,
    body?: unknown,
  ): Promise<boolean> {
    setBusy(true);
    const result = await callApi<unknown>(method, path, body);
    setBusy(false);
    if (!result.ok) {
      setError(result.message);
      return false;
    }
    setError(null);
    setVersion((v) => v + 1);
    onChanged?.();
    return true;
  }

  if (!payments) return null;
  const self = side === "invoice" ? payments.invoice : payments.txn;
  if (!self) return null;
  const empty = payments.links.length === 0 && payments.suggestions.length === 0;
  if (!payments.payable && empty) {
    if (side === "invoice") return null;
    return (
      <p className="text-sm text-muted-foreground">
        Only a payment out can be linked to an invoice.
      </p>
    );
  }
  const remaining = self.remaining;
  const left =
    payments.links.length > 0 ? leftLabel(side, remaining, self.currency, payments.refund) : null;
  const canLink = payments.payable && !settled(remaining);

  return (
    <section
      aria-labelledby={`payments-${id}`}
      className="flex flex-col gap-3 rounded-lg border bg-background px-4 py-3 text-sm"
      data-testid="payment-links"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id={`payments-${id}`} className="section-title">
          {paymentsHeading(side, payments.refund)}
        </h2>
        {left && (
          <span className="text-muted-foreground" data-testid="payments-left">
            {left}
          </span>
        )}
      </div>

      {payments.links.length === 0 && payments.suggestions.length === 0 && (
        <p className="text-muted-foreground">
          {side === "invoice" ? "No payment linked yet." : "No invoice linked yet."}
        </p>
      )}

      {payments.links.length === 0 && unlinked}

      {payments.links.length > 0 && (
        <ul className="flex flex-col divide-y" aria-label="Linked">
          {payments.links.map((link) => (
            <LinkedRow
              key={link.id}
              side={side}
              link={link}
              busy={busy}
              canChangeAmount={!payments.refund}
              onAmount={(value) => change("PATCH", linkPath(link.id), amountBody(value))}
              onUnlink={() => void change("DELETE", linkPath(link.id))}
            />
          ))}
        </ul>
      )}

      {payments.suggestions.length > 0 && (
        <div className="flex flex-col gap-1">
          <h3 className="text-xs font-medium text-muted-foreground">Suggested</h3>
          <ul className="flex flex-col divide-y" aria-label="Suggested">
            {payments.suggestions.map((s) => (
              <li
                key={s.id}
                className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2"
                data-testid="payment-suggestion"
              >
                <Other side={side} link={s} />
                <span className="text-xs text-muted-foreground">{matchLabel(s.score)}</span>
                <div className="flex gap-1">
                  <Button
                    size="sm"
                    disabled={busy}
                    onClick={() =>
                      void change("POST", LINKS_PATH, linkBody(side, id, otherId(side, s)))
                    }
                  >
                    Accept
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onClick={() => void change("DELETE", linkPath(s.id))}
                  >
                    Reject
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {canLink &&
        (searching ? (
          <ManualSearch
            side={side}
            id={id}
            busy={busy}
            onCancel={() => setSearching(false)}
            onLink={async (otherId) => {
              if (await change("POST", LINKS_PATH, linkBody(side, id, otherId))) {
                setSearching(false);
              }
            }}
          />
        ) : (
          <div>
            <Button size="sm" variant="outline" onClick={() => setSearching(true)}>
              <Link2 className="size-3.5" aria-hidden />
              Link manually
            </Button>
          </div>
        ))}

      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
    </section>
  );
}

const otherId = (side: Side, link: PaymentLink): string =>
  side === "invoice" ? link.txn.id : link.invoice.id;

/** The other side of a link: a transaction on an invoice, an invoice on a transaction. */
function Other({ side, link }: { side: Side; link: PaymentLink }) {
  return side === "invoice" ? (
    <span className="min-w-0 flex-1">
      <FromLink
        href={`/statements/${encodeURIComponent(link.txn.statementId)}`}
        className="break-words font-medium underline-offset-2 hover:underline"
      >
        {txnTitle(link.txn)}
      </FromLink>
      <span className="block text-xs text-muted-foreground">{txnAmount(link.txn)}</span>
    </span>
  ) : (
    <span className="min-w-0 flex-1">
      <FromLink
        href={`/invoices/${encodeURIComponent(link.invoice.id)}`}
        className="break-words font-medium underline-offset-2 hover:underline"
      >
        {invoiceTitle(link.invoice)}
      </FromLink>
      <span className="block text-xs text-muted-foreground">{invoiceAmount(link.invoice)}</span>
    </span>
  );
}

function LinkedRow({
  side,
  link,
  busy,
  canChangeAmount,
  onAmount,
  onUnlink,
}: {
  side: Side;
  link: PaymentLink;
  busy: boolean;
  /** A refund's link is all of it: its amount isn't changed by hand. */
  canChangeAmount: boolean;
  onAmount: (value: string) => Promise<boolean>;
  onUnlink: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(link.allocatedAmount);
  const [problem, setProblem] = useState<string | null>(null);

  async function save() {
    const error = amountError(value);
    setProblem(error);
    if (error) return;
    if (await onAmount(value)) setEditing(false);
  }

  return (
    <li className="flex flex-col gap-2 py-2" data-testid="payment-link">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Other side={side} link={link} />
        <span className="text-right">
          <span className="block font-medium tabular-nums" data-testid="allocated">
            {formatMoney(link.allocatedAmount, link.currency)}
          </span>
          <span className="block text-xs text-muted-foreground">
            {link.status === "auto" ? "Linked automatically" : "Linked by you"}
          </span>
        </span>
        <div className="flex gap-1">
          {canChangeAmount && (
            <Button
              size="icon"
              variant="ghost"
              className="size-8"
              aria-label="Change amount"
              disabled={busy}
              onClick={() => {
                setValue(link.allocatedAmount);
                setProblem(null);
                setEditing(!editing);
              }}
            >
              <Pencil className="size-3.5" aria-hidden />
            </Button>
          )}
          <Button size="sm" variant="ghost" disabled={busy} onClick={onUnlink}>
            Unlink
          </Button>
        </div>
      </div>
      {editing && (
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void save();
          }}
        >
          <label htmlFor={`amount-${link.id}`} className="text-muted-foreground">
            Amount of this payment{link.currency ? ` (${link.currency})` : ""}
          </label>
          <Input
            id={`amount-${link.id}`}
            inputMode="decimal"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            className="w-32 tabular-nums"
            aria-invalid={problem !== null}
          />
          <Button size="sm" type="submit" disabled={busy}>
            Save
          </Button>
          <Button size="sm" type="button" variant="ghost" onClick={() => setEditing(false)}>
            Cancel
          </Button>
          {problem && <p className="w-full text-destructive">{problem}</p>}
        </form>
      )}
    </li>
  );
}

function ManualSearch({
  side,
  id,
  busy,
  onCancel,
  onLink,
}: {
  side: Side;
  id: string;
  busy: boolean;
  onCancel: () => void;
  onLink: (otherId: string) => Promise<void>;
}) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<Candidate[] | null>(null);

  useEffect(() => {
    let live = true;
    const timer = setTimeout(() => {
      void callApi<unknown>("GET", candidatesPath(side, id, query)).then((result) => {
        if (live) setResults(result.ok ? parseCandidates(side, result.data) : []);
      });
    }, SEARCH_DELAY_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [side, id, query]);

  const label = side === "invoice" ? "Search payments" : "Search invoices";
  return (
    <div className="flex flex-col gap-2" data-testid="payment-search">
      <div className="flex items-center gap-2">
        <div className="relative flex-1">
          <Search
            className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground"
            aria-hidden
          />
          <Input
            id={`payment-search-${id}`}
            name="q"
            type="search"
            autoComplete="off"
            autoFocus
            aria-label={label}
            placeholder={
              side === "invoice"
                ? "Merchant, description or amount"
                : "Merchant, invoice number or amount"
            }
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="pl-8"
          />
        </div>
        <Button size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
      {results === null ? (
        <div aria-busy="true" className="h-10 animate-pulse rounded bg-muted" />
      ) : results.length === 0 ? (
        <p className="text-muted-foreground">
          {query.trim()
            ? "Nothing found."
            : side === "invoice"
              ? "No payments near this invoice's date. Search to look further."
              : "No invoices near this payment's date. Search to look further."}
        </p>
      ) : (
        <ul className="flex max-h-72 flex-col divide-y overflow-y-auto" aria-label="Results">
          {results.map((c) => {
            const key = c.side === "txn" ? c.txn.id : c.invoice.id;
            const title = c.side === "txn" ? txnTitle(c.txn) : invoiceTitle(c.invoice);
            const amount = c.side === "txn" ? txnAmount(c.txn) : invoiceAmount(c.invoice);
            const left =
              c.side === "txn"
                ? c.txn.remaining !== c.txn.amount
                  ? leftLabel("txn", c.txn.remaining, c.txn.currency)
                  : null
                : c.invoice.remaining !== c.invoice.total
                  ? leftLabel("invoice", c.invoice.remaining, c.invoice.currency)
                  : null;
            const match = matchLabel(c.score);
            return (
              <li
                key={key}
                className="flex items-center gap-3 py-2"
                data-testid="payment-candidate"
              >
                <span className="min-w-0 flex-1">
                  <span className="block break-words">{title}</span>
                  <span className="block text-xs text-muted-foreground">
                    {[amount, left, match].filter(Boolean).join(" · ")}
                  </span>
                </span>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => void onLink(key)}
                >
                  Link
                </Button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
