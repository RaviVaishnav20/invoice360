"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { ArrowLeftRight } from "lucide-react";

import { BackLink, useBackTarget, useOrigin } from "@/components/shell/back-link";
import { MatchChip } from "@/components/transactions/transaction-list";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { callApi } from "@/lib/api";
import { buildTree, flatten, parseCategories, type CategoryNode } from "@/lib/categories";
import { formatInvoiceDate, formatMoney, formatOriginal } from "@/lib/invoices";
import { withFrom } from "@/lib/origin";
import { TXN_TYPE_LABELS } from "@/lib/statements";
import {
  channelLabel,
  PAYEE_KINDS,
  PAYEE_KIND_LABELS,
  TRANSFER_KIND_LABELS,
  TRANSACTIONS_HREF,
  USER_TYPES,
  backHref,
  detailHref,
  formatAmount,
  parseTxnDetail,
  rowName,
  statusLabel,
  typeHasCategory,
  typeLabel,
  type InvoiceLink,
  type PayeeKind,
  type TxnDetail,
} from "@/lib/transactions";

/**
 * One transaction (S-29.3): what was printed and what was read from it, the invoices it pays,
 * its transfer pair, a card payment question (S-36.5), and the user's fixes: what it is, its
 * category, and "Always treat this merchant (or payee) as…". Every change counts in the ledger and the dashboards at once.
 */
export function TransactionDetail() {
  const { id } = useParams<{ id: string }>();
  const searchParams = useSearchParams();
  const from = searchParams.get("from");
  const back = useBackTarget(TRANSACTIONS_HREF, backHref);
  const [txn, setTxn] = useState<TxnDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [categories, setCategories] = useState<CategoryNode[]>([]);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", `/transactions/${encodeURIComponent(id)}`).then((result) => {
      if (!live) return;
      if (result.ok) {
        setTxn(parseTxnDetail(result.data));
        setError(null);
      } else {
        setError(result.message);
      }
    });
    void callApi<unknown>("GET", "/categories").then((result) => {
      if (live && result.ok) setCategories(flatten(buildTree(parseCategories(result.data))));
    });
    return () => {
      live = false;
    };
  }, [id]);

  return (
    <div className="flex max-w-3xl flex-col gap-section" data-testid="txn-detail">
      <BackLink target={back} />
      {error ? (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      ) : !txn ? (
        <div aria-busy="true" className="h-40 animate-pulse rounded-xl bg-muted" />
      ) : (
        <Loaded txn={txn} from={from} categories={categories} onChange={setTxn} />
      )}
    </div>
  );
}

function Loaded({
  txn,
  from,
  categories,
  onChange,
}: {
  txn: TxnDetail;
  from: string | null;
  categories: CategoryNode[];
  onChange: (txn: TxnDetail) => void;
}) {
  const origin = useOrigin();
  const place = [txn.merchantLocation, txn.merchantCity, txn.merchantCountry]
    .filter((p): p is string => !!p)
    .join(", ");
  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex min-w-0 flex-col gap-1">
          <h1 className="page-title break-words">{rowName(txn)}</h1>
          <p className="text-sm text-muted-foreground">
            {formatInvoiceDate(txn.date)}
            {txn.account ? ` · ${txn.account}` : ""}
          </p>
        </div>
        <div className="flex flex-col items-end gap-1">
          <span className="figure" data-testid="txn-amount">
            {formatAmount(txn)}
          </span>
          <MatchChip match={txn.match} />
        </div>
      </div>

      {txn.cardPaymentQuestion && <CardPaymentQuestion txn={txn} from={from} onChange={onChange} />}

      <Card>
        <CardHeader>
          <CardTitle>Description</CardTitle>
        </CardHeader>
        <CardContent>
          <dl className="grid grid-cols-[8rem_1fr] gap-x-4 gap-y-2">
            <dt className="text-muted-foreground">As printed</dt>
            <dd className="font-mono text-xs break-words" data-testid="txn-raw">
              {txn.description ?? "—"}
            </dd>
            <dt className="text-muted-foreground">Merchant</dt>
            <dd data-testid="txn-merchant">{txn.merchant ?? "None named"}</dd>
            {place && (
              <>
                <dt className="text-muted-foreground">Where</dt>
                <dd>{place}</dd>
              </>
            )}
            {txn.channel && (
              <>
                <dt className="text-muted-foreground">Paid by</dt>
                <dd>{channelLabel(txn.channel)}</dd>
              </>
            )}
            {txn.upiVpa && (
              <>
                <dt className="text-muted-foreground">UPI ID</dt>
                <dd className="break-all">{txn.upiVpa}</dd>
              </>
            )}
            {txn.foreignAmount && (
              <>
                <dt className="text-muted-foreground">Charged in</dt>
                <dd>
                  {formatOriginal(txn.foreignAmount, txn.foreignCurrency)}
                  {txn.fxFee ? ` · fee ${formatMoney(txn.fxFee, txn.currency)}` : ""}
                </dd>
              </>
            )}
            <dt className="text-muted-foreground">Statement</dt>
            <dd>
              <Link
                href={withFrom(`/statements/${encodeURIComponent(txn.statementId)}`, origin)}
                className="underline underline-offset-4"
              >
                Open the statement
              </Link>
            </dd>
          </dl>
        </CardContent>
      </Card>

      <ReclassifyCard txn={txn} categories={categories} onChange={onChange} />
      <RuleCard txn={txn} categories={categories} onChange={onChange} />

      <Card>
        <CardHeader>
          <CardTitle>Invoices</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          {txn.links.length === 0 && txn.suggestions.length === 0 && (
            <p className="text-muted-foreground">No invoice is linked to this transaction.</p>
          )}
          {txn.links.length > 0 && <LinkList title="Pays" links={txn.links} txn={txn} />}
          {txn.suggestions.length > 0 && (
            <LinkList title="Suggested" links={txn.suggestions} txn={txn} />
          )}
        </CardContent>
      </Card>

      {txn.pair && (
        <Card data-testid="txn-pair">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <ArrowLeftRight className="size-4" aria-hidden />
              {TRANSFER_KIND_LABELS[txn.pair.kind] ?? "Transfer"}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-1">
            <p>
              {txn.pair.other.direction === "credit" ? "Arrived in " : "Sent from "}
              <Link
                href={detailHref(txn.pair.other.id, from ?? "")}
                className="font-semibold underline underline-offset-4"
              >
                {txn.pair.other.account ?? "another account"}
              </Link>{" "}
              on {formatInvoiceDate(txn.pair.other.date)}:{" "}
              {formatMoney(txn.pair.other.amount, txn.pair.other.currency)}
            </p>
            {txn.pair.costAed && (
              <p className="text-muted-foreground">
                The move cost {formatMoney(txn.pair.costAed, "AED")}.
              </p>
            )}
            <p className="text-muted-foreground">
              Not counted as spending. If this money went to someone else, change what it is above.
            </p>
          </CardContent>
        </Card>
      )}
    </>
  );
}

/**
 * "Did this pay your card?" (S-36.5): a purchase and a card's payment of the same amount a day
 * apart, with nothing on the purchase to say it paid the card. It keeps counting until the user
 * answers: yes pairs the two (neither counts), no keeps the purchase and stops asking.
 */
function CardPaymentQuestion({
  txn,
  from,
  onChange,
}: {
  txn: TxnDetail;
  from: string | null;
  onChange: (txn: TxnDetail) => void;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const question = txn.cardPaymentQuestion;
  if (!question) return null;
  const card = question.kind === "card_payment";
  const other = question.other;

  async function answer(paid: boolean) {
    setSaving(true);
    setError(null);
    const result = await callApi<unknown>("POST", `/transactions/${txn.id}/card-payment`, {
      paid,
    });
    setSaving(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    const next = parseTxnDetail(result.data);
    if (next) onChange(next);
  }

  const otherLink = (
    <Link
      href={detailHref(other.id, from ?? "")}
      className="text-primary underline-offset-4 hover:underline"
    >
      {other.account ?? "another account"}
    </Link>
  );
  return (
    <Card data-testid="card-payment-question">
      <CardHeader>
        <CardTitle>
          {question.debit
            ? card
              ? "Did this pay your card?"
              : "Did this go to your own account?"
            : card
              ? "Did a purchase pay this?"
              : "Did this come from your own account?"}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <p>
          {question.debit ? (
            <>
              {formatMoney(other.amount, other.currency)} arrived in {otherLink} on{" "}
              {formatInvoiceDate(other.date)}.
            </>
          ) : (
            <>
              A purchase of {formatMoney(other.amount, other.currency)} from {otherLink} on{" "}
              {formatInvoiceDate(other.date)} may be this payment.
            </>
          )}{" "}
          If so, neither counts as spending. Until you answer, the purchase counts.
        </p>
        <div className="flex flex-wrap gap-2">
          <Button type="button" disabled={saving} onClick={() => void answer(true)}>
            {card ? "Yes, it paid the card" : "Yes, it's my transfer"}
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={saving}
            onClick={() => void answer(false)}
          >
            No, it&apos;s a purchase
          </Button>
        </div>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function LinkList({ title, links, txn }: { title: string; links: InvoiceLink[]; txn: TxnDetail }) {
  const origin = useOrigin();
  return (
    <div className="flex flex-col gap-1">
      <h3 className="field-label uppercase">{title}</h3>
      <ul className="flex flex-col gap-1">
        {links.map((k) => (
          <li key={k.id} className="flex flex-wrap items-baseline justify-between gap-2">
            <Link
              href={withFrom(`/invoices/${encodeURIComponent(k.invoiceId)}`, origin)}
              className="underline underline-offset-4"
            >
              {k.merchant ?? "Invoice"} · {formatInvoiceDate(k.date)}
            </Link>
            <span className="text-muted-foreground tabular-nums">
              {formatMoney(k.allocated, txn.currency)}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function CategorySelect({
  id,
  value,
  categories,
  current,
  disabled,
  emptyLabel,
  onChange,
}: {
  id: string;
  value: string;
  categories: CategoryNode[];
  current: string | null;
  disabled?: boolean;
  emptyLabel: string;
  onChange: (value: string) => void;
}) {
  const known = !value || categories.some((c) => c.id === value);
  return (
    <NativeSelect
      id={id}
      value={value}
      disabled={disabled}
      onChange={(e) => onChange(e.target.value)}
    >
      <option value="">{emptyLabel}</option>
      {!known && <option value={value}>{current ?? "…"}</option>}
      {categories.map((c) => (
        <option key={c.id} value={c.id}>
          {`${"\u00a0\u00a0".repeat(c.depth)}${c.name}`}
        </option>
      ))}
    </NativeSelect>
  );
}

function ReclassifyCard({
  txn,
  categories,
  onChange,
}: {
  txn: TxnDetail;
  categories: CategoryNode[];
  onChange: (txn: TxnDetail) => void;
}) {
  const [type, setType] = useState<string>(txn.txnType ?? "");
  const [categoryId, setCategoryId] = useState(txn.categoryId ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const withCategory = typeHasCategory(type || null, txn.direction);
  const instalment = txn.txnType === "instalment";
  const changed = type !== (txn.txnType ?? "") || categoryId !== (txn.categoryId ?? "");

  async function save() {
    setSaving(true);
    setError(null);
    const result = await callApi<unknown>("PUT", `/transactions/${txn.id}`, {
      txn_type: type,
      category_id: withCategory && categoryId ? categoryId : null,
    });
    setSaving(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    const next = parseTxnDetail(result.data);
    if (next) {
      onChange(next);
      setSaved(true);
    }
  }

  return (
    <Card data-testid="reclassify">
      <CardHeader>
        <CardTitle>How it counts</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <p data-testid="txn-status">
          <span className="font-semibold">{typeLabel(txn.txnType)}</span>
          {txn.category ? ` · ${txn.category}` : ""}
          <span className="text-muted-foreground"> · {statusLabel(txn)}</span>
          {txn.txnTypeSource === "user" && (
            <span className="text-muted-foreground"> · set by you</span>
          )}
        </p>
        {instalment ? (
          <p className="text-muted-foreground">
            An instalment follows the purchase it pays off, so it can&apos;t be changed here.
          </p>
        ) : (
          <form
            className="grid gap-4 sm:grid-cols-[1fr_1fr_auto] sm:items-end"
            onSubmit={(e) => {
              e.preventDefault();
              void save();
            }}
          >
            <div className="flex flex-col gap-field">
              <Label htmlFor="reclassify-type">What it is</Label>
              <NativeSelect
                id="reclassify-type"
                value={type}
                onChange={(e) => {
                  setType(e.target.value);
                  setSaved(false);
                }}
              >
                {!type && <option value="">Pick one</option>}
                {USER_TYPES.map((t) => (
                  <option key={t} value={t}>
                    {TXN_TYPE_LABELS[t]}
                  </option>
                ))}
              </NativeSelect>
            </div>
            <div className="flex flex-col gap-field">
              <Label htmlFor="reclassify-category">Category</Label>
              <CategorySelect
                id="reclassify-category"
                value={withCategory ? categoryId : ""}
                categories={categories}
                current={txn.category}
                disabled={!withCategory}
                emptyLabel={withCategory ? "Worked out for you" : "No category"}
                onChange={(value) => {
                  setCategoryId(value);
                  setSaved(false);
                }}
              />
            </div>
            <Button type="submit" className="sm:min-w-28" disabled={saving || !type || !changed}>
              {saving ? "Saving…" : "Save"}
            </Button>
          </form>
        )}
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        {saved && !error && (
          <p role="status" className="text-sm text-muted-foreground">
            Saved. Your dashboards count it this way now.
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function RuleCard({
  txn,
  categories,
  onChange,
}: {
  txn: TxnDetail;
  categories: CategoryNode[];
  onChange: (txn: TxnDetail) => void;
}) {
  const sent = txn.txnType === "sent_to_others";
  if (!txn.hasMerchant && !sent) return null;
  return (
    <Card data-testid="rule">
      <CardHeader>
        <CardTitle>Always treat {txn.merchant ? `“${txn.merchant}”` : "this payee"} as…</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {sent ? (
          <PayeeForm txn={txn} onChange={onChange} />
        ) : (
          <MerchantForm txn={txn} categories={categories} onChange={onChange} />
        )}
      </CardContent>
    </Card>
  );
}

function MerchantForm({
  txn,
  categories,
  onChange,
}: {
  txn: TxnDetail;
  categories: CategoryNode[];
  onChange: (txn: TxnDetail) => void;
}) {
  const [type, setType] = useState<string>(txn.rule?.txnType ?? "");
  const [categoryId, setCategoryId] = useState(txn.rule?.categoryId ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const categoryAllowed = !type || typeHasCategory(type, txn.direction);

  async function save() {
    setSaving(true);
    setError(null);
    const result = await callApi<{ rows?: unknown; transaction?: unknown }>(
      "POST",
      `/transactions/${txn.id}/rule`,
      {
        target: "merchant",
        txn_type: type || null,
        category_id: categoryAllowed && categoryId ? categoryId : null,
      },
    );
    setSaving(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    const rows = typeof result.data.rows === "number" ? result.data.rows : 0;
    const next = parseTxnDetail(result.data.transaction);
    setNote(
      `Saved. ${rows} transaction${rows === 1 ? "" : "s"} updated, and new ones will follow.`,
    );
    if (next) onChange(next);
  }

  return (
    <>
      {txn.rule && (
        <p className="text-muted-foreground" data-testid="rule-summary">
          Your rule:{" "}
          {[txn.rule.txnType ? TXN_TYPE_LABELS[txn.rule.txnType] : null, txn.rule.category]
            .filter(Boolean)
            .join(" · ")}
        </p>
      )}
      <form
        className="grid gap-4 sm:grid-cols-[1fr_1fr_auto] sm:items-end"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <div className="flex flex-col gap-field">
          <Label htmlFor="rule-type">What it is</Label>
          <NativeSelect id="rule-type" value={type} onChange={(e) => setType(e.target.value)}>
            <option value="">Leave as worked out</option>
            {USER_TYPES.map((t) => (
              <option key={t} value={t}>
                {TXN_TYPE_LABELS[t]}
              </option>
            ))}
          </NativeSelect>
        </div>
        <div className="flex flex-col gap-field">
          <Label htmlFor="rule-category">Category</Label>
          <CategorySelect
            id="rule-category"
            value={categoryAllowed ? categoryId : ""}
            categories={categories}
            current={txn.rule?.category ?? null}
            disabled={!categoryAllowed}
            emptyLabel={categoryAllowed ? "Leave as worked out" : "No category"}
            onChange={setCategoryId}
          />
        </div>
        <Button
          type="submit"
          variant="outline"
          className="sm:min-w-28"
          disabled={saving || (!type && !(categoryAllowed && categoryId))}
        >
          {saving ? "Saving…" : txn.rule ? "Update rule" : "Save rule"}
        </Button>
      </form>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {note && !error && (
        <p role="status" className="text-sm text-muted-foreground">
          {note}
        </p>
      )}
    </>
  );
}

function PayeeForm({ txn, onChange }: { txn: TxnDetail; onChange: (txn: TxnDetail) => void }) {
  const [kind, setKind] = useState<PayeeKind>(txn.payee?.kind ?? "friend");
  const [counts, setCounts] = useState(txn.payee ? txn.payee.countsAsSpend : kind !== "own");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  async function save() {
    setSaving(true);
    setError(null);
    const result = await callApi<{ transaction?: unknown }>(
      "POST",
      `/transactions/${txn.id}/rule`,
      { target: "payee", payee_kind: kind, counts_as_spend: counts },
    );
    setSaving(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    const next = parseTxnDetail(result.data.transaction);
    setNote("Saved. Money sent to them follows this from now on.");
    if (next) onChange(next);
  }

  return (
    <>
      {txn.payee && (
        <p className="text-muted-foreground" data-testid="payee-summary">
          Payee {txn.payee.name}: {PAYEE_KIND_LABELS[txn.payee.kind].toLowerCase()},{" "}
          {txn.payee.countsAsSpend ? "counted as spending" : "not counted"}. Manage payees in{" "}
          <Link href="/settings#payees" className="underline underline-offset-4">
            Settings
          </Link>
          .
        </p>
      )}
      <form
        className="grid gap-4 sm:grid-cols-[1fr_auto_auto] sm:items-end"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <div className="flex flex-col gap-field">
          <Label htmlFor="payee-kind">Who they are</Label>
          <NativeSelect
            id="payee-kind"
            value={kind}
            onChange={(e) => {
              const next = e.target.value as PayeeKind;
              setKind(next);
              setCounts(next !== "own");
            }}
          >
            {PAYEE_KINDS.map((k) => (
              <option key={k} value={k}>
                {PAYEE_KIND_LABELS[k]}
              </option>
            ))}
          </NativeSelect>
        </div>
        <label className="flex h-8 items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={counts}
            onChange={(e) => setCounts(e.target.checked)}
            className="size-4"
          />
          Count as spending
        </label>
        <Button type="submit" variant="outline" className="sm:min-w-28" disabled={saving}>
          {saving ? "Saving…" : "Save payee"}
        </Button>
      </form>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {note && !error && (
        <p role="status" className="text-sm text-muted-foreground">
          {note}
        </p>
      )}
    </>
  );
}
