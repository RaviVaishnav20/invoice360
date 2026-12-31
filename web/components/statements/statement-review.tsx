"use client";

import { Fragment, type RefObject, useCallback, useEffect, useRef, useState } from "react";
import { useParams } from "next/navigation";
import { Check, Link2, Loader2, Pencil, X } from "lucide-react";
import { cn } from "cn";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { SortableHeader } from "@/components/ui/sortable-header";
import { BackLink, useBackTarget } from "@/components/shell/back-link";
import { useRestoreOnReturn } from "@/components/shell/return-place";
import { useViewAs } from "@/components/shell/view-as";
import { PaymentLinks } from "@/components/payments/payment-links";
import { AccountForm } from "@/components/settings/accounts";
import { DocumentViewer } from "@/components/viewer/document-viewer";
import {
  ACCOUNTS_PATH,
  accountDetail,
  accountName,
  bankCountry,
  parseAccounts,
  type Account,
} from "@/lib/accounts";
import { callApi } from "@/lib/api";
import { formatDay } from "@/lib/fx-rates";
import { formatMoney } from "@/lib/invoices";
import { sortRows, type SortColumn } from "@/lib/sort";
import { useUrlSort } from "@/lib/use-url-sort";
import {
  HEADER_LABELS,
  checkDetail,
  checkLabel,
  checkSummary,
  readFromLine,
  headerFieldsFor,
  headerForm,
  headerFormError,
  isDirty,
  canAddAccount,
  merchantPlace,
  parseStatement,
  pickableAccounts,
  promptQuestion,
  rowForm,
  rowFormError,
  rowDay,
  rowTags,
  toHeaderBody,
  toRowBody,
  type HeaderForm,
  type RowForm,
  type Statement,
  type StatementRow,
  type TransferPrompt,
} from "@/lib/statements";
import { openUrl, parseDocumentDetail, viewSource, type ViewerDocument } from "@/lib/viewer";

/**
 * A bank or card statement's review screen (S-25.3): the document on the left, and on the right
 * the balance checks, the printed totals and every row. Rows whose balance doesn't add up are
 * highlighted; choosing a row shows its page. Each save runs the checks again.
 */
/**
 * Brings `target` into view when the statement first opens. Only once: Next.js shows a page left
 * behind again on the way back (running its effects again), and then the place it was left at is
 * put back instead (`useRestoreOnReturn`).
 */
function useScrollIntoViewOnce(target: RefObject<HTMLElement | null>) {
  const done = useRef(false);
  useEffect(() => {
    if (done.current) return;
    done.current = true;
    target.current?.scrollIntoView({ block: "center" });
  }, [target]);
}

// The rows table sorts in the browser (S-34.13); its own order is the statement's, row by row.
// One statement is in one currency, so amounts compare as printed.
const ROW_SORT_KEYS = ["row", "date", "description", "debit", "credit", "balance"] as const;
const ROW_SORT: Record<(typeof ROW_SORT_KEYS)[number], SortColumn<StatementRow>> = {
  row: { kind: "number", value: (r) => r.rowNo },
  date: { kind: "date", value: (r) => r.date },
  description: { kind: "text", value: (r) => r.merchant ?? r.description },
  debit: { kind: "number", value: (r) => r.debit },
  credit: { kind: "number", value: (r) => r.credit },
  balance: { kind: "number", value: (r) => r.balance },
};

export function StatementReview() {
  const { id: statementId } = useParams<{ id: string }>();
  const back = useBackTarget("/accounts");
  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-2">
        <BackLink target={back} />
      </div>
      <StatementView statementId={statementId} />
    </div>
  );
}

function StatementView({ statementId }: { statementId: string }) {
  const [statement, setStatement] = useState<Statement | null>(null);
  const [doc, setDoc] = useState<ViewerDocument | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [jumpTo, setJumpTo] = useState<{ page: number; at: number } | null>(null);
  const viewingAs = useViewAs() !== null;
  // Back from an invoice opened here (S-34.10).
  useRestoreOnReturn(statement !== null || loadError !== null);

  useEffect(() => {
    if (viewingAs) return;
    let live = true;
    void callApi<unknown>("GET", `/statements/${encodeURIComponent(statementId)}`).then(
      async (result) => {
        if (!live) return;
        const parsed = result.ok ? parseStatement(result.data) : null;
        if (!parsed) {
          setLoadError(result.ok ? "Couldn't open this statement." : result.message);
          return;
        }
        setStatement(parsed);
        const firstFailed = parsed.rows.find((r) => r.check === "failed");
        if (firstFailed) setJumpTo({ page: firstFailed.amountPageNo, at: Date.now() });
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
  }, [statementId, viewingAs]);

  // After a payment link changes (S-28.2), so the rows' "Invoice linked" tags follow.
  const reload = async () => {
    const result = await callApi<unknown>("GET", `/statements/${encodeURIComponent(statementId)}`);
    const parsed = result.ok ? parseStatement(result.data) : null;
    if (parsed) setStatement(parsed);
  };

  if (viewingAs) {
    return <p className="text-sm text-muted-foreground">A statement is private to its owner.</p>;
  }
  if (loadError) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {loadError}
      </p>
    );
  }
  if (!statement)
    return <div aria-busy="true" className="h-96 animate-pulse rounded-lg bg-muted" />;
  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <section
        aria-label="Document"
        className="flex h-[70vh] min-h-96 flex-col overflow-hidden rounded-lg border surface-card lg:sticky lg:top-4"
      >
        {doc ? (
          <DocumentViewer source={viewSource(doc)} openUrl={openUrl(doc)} jumpTo={jumpTo} />
        ) : (
          <div aria-busy="true" className="m-4 flex-1 animate-pulse rounded-lg bg-muted" />
        )}
      </section>
      <div className="flex min-w-0 flex-col gap-4">
        <Summary statement={statement} />
        <Totals statement={statement} onSaved={setStatement} />
        {statement.transferPrompts.length > 0 && (
          <TransferPrompts
            statement={statement}
            onSaved={setStatement}
            onShowPage={(page) => setJumpTo({ page, at: Date.now() })}
          />
        )}
        <Rows
          statement={statement}
          onSaved={setStatement}
          onReload={() => void reload()}
          onShowPage={(page) => setJumpTo({ page, at: Date.now() })}
        />
      </div>
    </div>
  );
}

function Summary({ statement }: { statement: Statement }) {
  const failed = statement.checkStatus === "failed";
  const period =
    statement.periodStart && statement.periodEnd
      ? `${formatDay(statement.periodStart)} to ${formatDay(statement.periodEnd)}`
      : null;
  const readFrom = readFromLine(statement.pages);
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="min-w-0 truncate page-title" data-testid="statement-title">
          {statement.accountLabel ?? "Statement"}
        </h1>
        <span className="rounded-full bg-muted px-2 py-1 text-xs text-muted-foreground">
          {statement.accountType === "credit_card" ? "Card statement" : "Bank statement"}
        </span>
      </div>
      {period && <p className="-mt-1 text-sm text-muted-foreground">{period}</p>}
      {readFrom && (
        <p className="-mt-1 text-xs text-muted-foreground" data-testid="statement-read-from">
          {readFrom}
        </p>
      )}
      <p
        role="status"
        data-testid="statement-check-summary"
        className={cn(
          "rounded-lg border px-4 py-4 text-sm",
          failed
            ? "border-destructive/40 bg-destructive/5 text-destructive"
            : "bg-muted/40 text-foreground",
        )}
      >
        {checkSummary(statement)}
        {failed && " Fix the misread values below; the checks run again on each save."}
      </p>
    </div>
  );
}

function Totals({ statement, onSaved }: { statement: Statement; onSaved: (s: Statement) => void }) {
  const saved = headerForm(statement);
  const [form, setForm] = useState<HeaderForm>(saved);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // A save elsewhere (a row) brings new totals: start again from them.
  const [seen, setSeen] = useState(statement);
  if (seen !== statement) {
    setSeen(statement);
    setForm(saved);
  }
  const fields = headerFieldsFor(statement.accountType);
  const dirty = isDirty(form, saved);
  // No row is flagged but a printed total doesn't add up: open at that check (S-34.10).
  const [firstFailedCheck] = useState(() =>
    statement.rows.some((r) => r.check === "failed")
      ? null
      : (statement.checks.find((c) => !c.ok)?.name ?? null),
  );
  const firstFailedCheckItem = useRef<HTMLLIElement>(null);
  useScrollIntoViewOnce(firstFailedCheckItem);

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    const invalid = headerFormError(form);
    if (invalid) {
      setError(invalid);
      return;
    }
    setSaving(true);
    setError(null);
    const result = await callApi<unknown>(
      "PUT",
      `/statements/${encodeURIComponent(statement.id)}`,
      toHeaderBody(form),
    );
    setSaving(false);
    const next = result.ok ? parseStatement(result.data) : null;
    if (!next) {
      setError(
        result.ok ? "Saved, but couldn't show the result. Reload the page." : result.message,
      );
      return;
    }
    onSaved(next);
  };

  return (
    <form
      onSubmit={(e) => void save(e)}
      className="flex flex-col gap-4 rounded-lg border surface-card p-4"
      data-testid="statement-totals"
    >
      <h2 className="section-title">Totals</h2>
      {statement.checks.length > 0 && (
        <ul className="flex flex-col gap-row" aria-label="Checks">
          {statement.checks.map((c) => (
            <li
              key={c.name}
              ref={c.name === firstFailedCheck ? firstFailedCheckItem : undefined}
              className="flex items-start gap-2 text-sm"
              data-testid="total-check"
              data-ok={c.ok}
            >
              {c.ok ? (
                <Check className="mt-1 size-4 shrink-0 text-emerald-600" aria-label="Adds up" />
              ) : (
                <X className="mt-1 size-4 shrink-0 text-destructive" aria-label="Doesn't add up" />
              )}
              <span className="flex flex-col">
                <span className={cn(!c.ok && "text-destructive")}>{checkLabel(c.name)}</span>
                {checkDetail(c, statement.currency) && (
                  <span className="text-xs tabular-nums text-muted-foreground">
                    {checkDetail(c, statement.currency)}
                  </span>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
      <fieldset
        className="grid grid-cols-1 gap-4 sm:grid-cols-2"
        disabled={!statement.editable || saving}
      >
        <legend className="sr-only">Printed totals</legend>
        {fields.map((field) => {
          const id = `statement-${field}`;
          return (
            <div key={field} className="flex flex-col gap-field">
              <Label htmlFor={id}>{HEADER_LABELS[field]}</Label>
              <Input
                id={id}
                name={field}
                inputMode="decimal"
                className="tabular-nums"
                value={form[field]}
                placeholder="Not printed"
                onChange={(e) => setForm((f) => ({ ...f, [field]: e.target.value }))}
              />
            </div>
          );
        })}
      </fieldset>
      <div className="flex items-center gap-2">
        <Button
          type="submit"
          disabled={!dirty || saving || !statement.editable}
          data-testid="statement-totals-save"
        >
          {saving ? "Saving…" : "Save totals"}
        </Button>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        {!statement.editable && (
          <p className="text-sm text-muted-foreground">Being read again. Try again in a moment.</p>
        )}
      </div>
    </form>
  );
}

/**
 * Probable own transfers on this statement (S-27.3): a debit that looks like it went to the user's
 * own account, with no other side yet. "Yes, add it" adds the account the description names;
 * "Which account?" picks one of the user's, or adds a new one in place (S-34.8); "Not mine" counts
 * it as money sent to others. Until that account's statement confirms it, it isn't counted.
 */
function TransferPrompts({
  statement,
  onSaved,
  onShowPage,
}: {
  statement: Statement;
  onSaved: (s: Statement) => void;
  onShowPage: (page: number) => void;
}) {
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  /** The waiting prompt whose account is being changed. */
  const [changing, setChanging] = useState<string | null>(null);
  /** The prompt with the add-account form open. */
  const [adding, setAdding] = useState<string | null>(null);
  const rows = new Map(statement.rows.map((r) => [r.id, r]));

  const loadAccounts = useCallback(async () => {
    const result = await callApi<unknown>("GET", ACCOUNTS_PATH);
    setAccounts(result.ok ? parseAccounts(result.data) : []);
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loads once on mount
    void loadAccounts();
  }, [loadAccounts]);

  async function answer(
    prompt: TransferPrompt,
    action: "add-account" | "not-mine" | "account",
    accountId?: string,
  ) {
    setPending(`${prompt.id}:${action}`);
    setError(null);
    const result = await callApi<unknown>(
      "POST",
      `/statements/${encodeURIComponent(statement.id)}/transfer-prompts/${encodeURIComponent(prompt.id)}/${action}`,
      accountId ? { account_id: accountId } : undefined,
    );
    setPending(null);
    const parsed = result.ok ? parseStatement(result.data) : null;
    if (!parsed) {
      setError(result.ok ? "Couldn't save. Try again." : result.message);
      return;
    }
    setChanging(null);
    onSaved(parsed);
  }

  return (
    <section
      id="transfers"
      aria-label="Transfers to check"
      className="flex scroll-mt-6 flex-col gap-4 rounded-lg border surface-card p-4"
    >
      <h2 className="section-title">
        Transfers to check{" "}
        <span className="font-normal text-muted-foreground">
          ({statement.transferPrompts.length})
        </span>
      </h2>
      <ul className="flex flex-col divide-y">
        {statement.transferPrompts.map((prompt) => {
          const row = rows.get(prompt.transactionId);
          const busy = pending?.startsWith(`${prompt.id}:`) ?? false;
          const picking = prompt.state === "ask" || changing === prompt.id;
          return (
            <li
              key={prompt.id}
              data-testid="transfer-prompt"
              className="flex flex-col gap-2 py-4 first:pt-0 last:pb-0"
            >
              {row && (
                <button
                  type="button"
                  onClick={() => onShowPage(row.amountPageNo)}
                  className="flex min-w-0 items-baseline justify-between gap-2 text-left text-sm hover:underline"
                >
                  <span className="min-w-0 truncate">
                    <span className="text-muted-foreground">
                      {row.date ? formatDay(row.date) : "No date"} ·{" "}
                    </span>
                    {row.merchant ?? row.description ?? "No description"}
                  </span>
                  <span className="shrink-0 tabular-nums">
                    {formatMoney(row.debit ?? "0", statement.currency)}
                  </span>
                </button>
              )}
              <p className="text-sm text-muted-foreground">{promptQuestion(prompt)}</p>
              {adding === prompt.id && (
                <AccountForm
                  account={null}
                  homeCountry={null}
                  formId={`prompt-${prompt.id}`}
                  defaults={{
                    type: "savings",
                    country: bankCountry(prompt.bank),
                    bank: prompt.bank,
                    last4: prompt.last4,
                  }}
                  onCancel={() => setAdding(null)}
                  onSaved={(saved) => {
                    setAdding(null);
                    void loadAccounts();
                    void answer(prompt, "account", saved.id);
                  }}
                />
              )}
              <div
                className={cn("flex flex-wrap items-end gap-2", adding === prompt.id && "hidden")}
              >
                {picking && (
                  <AccountPicker
                    prompt={prompt}
                    accounts={
                      accounts === null
                        ? null
                        : pickableAccounts(accounts, prompt, statement.accountId)
                    }
                    disabled={busy}
                    onPick={(accountId) => void answer(prompt, "account", accountId)}
                    onNew={() => setAdding(prompt.id)}
                  />
                )}
                {canAddAccount(prompt) && (
                  <Button
                    type="button"
                    disabled={busy}
                    onClick={() => void answer(prompt, "add-account")}
                  >
                    {pending === `${prompt.id}:add-account` && (
                      <Loader2 className="animate-spin" aria-hidden />
                    )}
                    Yes, add it
                  </Button>
                )}
                {prompt.state === "waiting" && changing !== prompt.id && (
                  <Button
                    type="button"
                    variant="outline"
                    disabled={busy}
                    onClick={() => setChanging(prompt.id)}
                  >
                    Change account
                  </Button>
                )}
                {changing === prompt.id && (
                  <Button
                    type="button"
                    variant="ghost"
                    disabled={busy}
                    onClick={() => setChanging(null)}
                  >
                    Keep {prompt.accountLabel ?? "this account"}
                  </Button>
                )}
                <Button
                  type="button"
                  variant="outline"
                  disabled={busy}
                  onClick={() => void answer(prompt, "not-mine")}
                >
                  {pending === `${prompt.id}:not-mine` && (
                    <Loader2 className="animate-spin" aria-hidden />
                  )}
                  Not mine
                </Button>
              </div>
            </li>
          );
        })}
      </ul>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </section>
  );
}

const NEW_ACCOUNT = "new";

/** "Which account?": the user's accounts, then "A new account…" (S-34.8). */
function AccountPicker({
  prompt,
  accounts,
  disabled,
  onPick,
  onNew,
}: {
  prompt: TransferPrompt;
  accounts: Account[] | null;
  disabled: boolean;
  onPick: (accountId: string) => void;
  onNew: () => void;
}) {
  const id = `prompt-account-${prompt.id}`;
  return (
    <div className="flex w-full min-w-0 flex-col gap-2 sm:w-72">
      <Label htmlFor={id} className="text-xs text-muted-foreground">
        Which account did it go to?
      </Label>
      <NativeSelect
        id={id}
        // Always shows the placeholder: choosing answers at once.
        value=""
        disabled={disabled || accounts === null}
        onChange={(e) => {
          const value = e.target.value;
          if (value === NEW_ACCOUNT) onNew();
          else if (value) onPick(value);
        }}
      >
        <option value="" disabled>
          {accounts === null ? "Loading your accounts…" : "Choose an account"}
        </option>
        {(accounts ?? []).map((a) => (
          <option key={a.id} value={a.id}>
            {accountName(a)} · {accountDetail(a)}
          </option>
        ))}
        <option value={NEW_ACCOUNT}>A new account…</option>
      </NativeSelect>
    </div>
  );
}

/**
 * "Not a repeat" (S-36.4): the row was taken for one an earlier statement of the account printed
 * already, but it is a charge of its own. It counts again, and stays counted.
 */
function NotRepeatButton({
  statementId,
  row,
  onSaved,
}: {
  statementId: string;
  row: StatementRow;
  onSaved: (s: Statement) => void;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const keep = async (event: React.MouseEvent) => {
    event.stopPropagation();
    setSaving(true);
    setError(null);
    const result = await callApi<unknown>(
      "POST",
      `/statements/${encodeURIComponent(statementId)}/transactions/${encodeURIComponent(row.id)}/not-repeat`,
    );
    setSaving(false);
    const next = result.ok ? parseStatement(result.data) : null;
    if (!next) {
      setError(result.ok ? "Done, but couldn't show the result. Reload the page." : result.message);
      return;
    }
    onSaved(next);
  };

  return (
    <>
      <Button
        type="button"
        variant="link"
        className="mt-1 flex h-auto px-0 py-1 text-xs md:h-auto"
        disabled={saving}
        onClick={(e) => void keep(e)}
        data-testid="not-repeat"
      >
        {saving ? "Saving…" : "Not a repeat"}
      </Button>
      {error && (
        <span role="alert" className="block text-xs text-destructive">
          {error}
        </span>
      )}
    </>
  );
}

function Rows({
  statement,
  onSaved,
  onReload,
  onShowPage,
}: {
  statement: Statement;
  onSaved: (s: Statement) => void;
  onReload: () => void;
  onShowPage: (page: number) => void;
}) {
  const failedCount = statement.rows.filter((r) => r.check === "failed").length;
  const [onlyFailed, setOnlyFailed] = useState(failedCount > 0);
  // Opened at the first row that doesn't add up (S-34.10): chosen, open to edit, in view. Its page
  // is shown by the viewer already (`StatementView`).
  const [firstFailed] = useState(() => statement.rows.find((r) => r.check === "failed") ?? null);
  const [editing, setEditing] = useState<string | null>(
    statement.editable ? (firstFailed?.id ?? null) : null,
  );
  const [paying, setPaying] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(firstFailed?.id ?? null);
  const firstFailedRow = useRef<HTMLTableRowElement>(null);
  useScrollIntoViewOnce(firstFailedRow);
  const [sort, sortBy] = useUrlSort(ROW_SORT_KEYS);
  const header = { state: sort, onSort: sortBy };
  const rows = sortRows(
    onlyFailed && failedCount > 0
      ? statement.rows.filter((r) => r.check === "failed" || r.id === editing)
      : statement.rows,
    ROW_SORT,
    sort,
  );
  const currency = statement.currency;
  // A card statement prints no running balance: leave the empty column out.
  const balances = statement.rows.some((r) => r.balance !== null || r.expectedBalance !== null);
  const columns = balances ? 7 : 6;

  const choose = (row: StatementRow) => {
    setSelected(row.id);
    onShowPage(row.amountPageNo);
  };

  return (
    <section
      className="flex flex-col gap-2 rounded-lg border surface-card"
      aria-label="Transactions"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 pt-4">
        <h2 className="section-title">
          Transactions{" "}
          <span className="font-normal text-muted-foreground">({statement.rows.length})</span>
        </h2>
        {failedCount > 0 && (
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={onlyFailed}
              onChange={(e) => setOnlyFailed(e.target.checked)}
              data-testid="only-failed"
            />
            Only rows that don&apos;t add up
          </label>
        )}
      </div>
      <div className="@container overflow-x-auto">
        <table className="w-full text-sm" data-testid="statement-rows">
          <thead className="table-head border-b">
            <tr>
              <SortableHeader {...header} label="#" sortKey="row" className="px-2 py-2 pl-4" />
              <SortableHeader {...header} label="Date" sortKey="date" className="px-2 py-2" />
              <SortableHeader
                {...header}
                label="Description"
                sortKey="description"
                className="px-2 py-2"
              />
              <SortableHeader
                {...header}
                label="Debit"
                sortKey="debit"
                numeric
                className="px-2 py-2"
              />
              <SortableHeader
                {...header}
                label="Credit"
                sortKey="credit"
                numeric
                className="px-2 py-2"
              />
              {balances && (
                <SortableHeader
                  {...header}
                  label="Balance"
                  sortKey="balance"
                  numeric
                  className="px-2 py-2"
                />
              )}
              <th className="px-2 py-2 pr-4">
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const failed = row.check === "failed";
              return (
                <Fragment key={row.id}>
                  <tr
                    ref={row.id === firstFailed?.id ? firstFailedRow : undefined}
                    data-testid="statement-row"
                    data-check={row.check ?? "none"}
                    data-duplicate={row.duplicate || undefined}
                    aria-selected={selected === row.id}
                    onClick={() => choose(row)}
                    className={cn(
                      "cursor-pointer border-b align-top last:border-0 hover:bg-muted/50",
                      failed && "bg-destructive/10 hover:bg-destructive/15",
                      !row.counted && !failed && "text-muted-foreground",
                      selected === row.id && "outline outline-2 -outline-offset-2 outline-ring",
                    )}
                  >
                    <td className="px-2 py-2 pl-4 tabular-nums text-muted-foreground">
                      {row.rowNo}
                    </td>
                    <td className="whitespace-nowrap px-2 py-2">
                      {rowDay(row.date, statement.rows)}
                    </td>
                    <td className="max-w-64 px-2 py-2">
                      {row.merchant && (
                        <span className="block break-words font-semibold" data-testid="merchant">
                          {row.merchant}
                          {merchantPlace(row) && (
                            <span className="font-normal text-muted-foreground">
                              {" · "}
                              {merchantPlace(row)}
                            </span>
                          )}
                        </span>
                      )}
                      <span
                        className={cn(
                          "line-clamp-2 break-words",
                          row.merchant && "text-xs text-muted-foreground",
                        )}
                      >
                        {row.description ?? ""}
                      </span>
                      {rowTags(row).map((tag) => (
                        <span
                          key={tag.key}
                          className="mr-1 mt-1 inline-block rounded bg-muted px-2 py-1 text-xs"
                          data-testid={`${tag.key}-row`}
                          title={tag.title}
                        >
                          {tag.label}
                        </span>
                      ))}
                      {row.duplicate && (
                        <NotRepeatButton statementId={statement.id} row={row} onSaved={onSaved} />
                      )}
                    </td>
                    <td className="whitespace-nowrap px-2 py-2 text-right tabular-nums">
                      {row.debit ? formatMoney(row.debit, null) : ""}
                    </td>
                    <td className="whitespace-nowrap px-2 py-2 text-right tabular-nums">
                      {row.credit ? formatMoney(row.credit, null) : ""}
                    </td>
                    {balances && (
                      <td className="whitespace-nowrap px-2 py-2 text-right tabular-nums">
                        {row.balance ? formatMoney(row.balance, null) : ""}
                        {failed && row.expectedBalance && (
                          <span
                            className="block text-xs text-destructive"
                            data-testid="expected-balance"
                          >
                            Expected {formatMoney(row.expectedBalance, null)}
                          </span>
                        )}
                      </td>
                    )}
                    <td className="px-2 py-1 pr-4">
                      <div className="flex flex-col items-end gap-1">
                        {row.debit && (
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon"
                            className={cn(row.payment && "text-primary")}
                            aria-label={`Invoices paid by row ${row.rowNo}`}
                            aria-expanded={paying === row.id}
                            onClick={(e) => {
                              e.stopPropagation();
                              choose(row);
                              setPaying(paying === row.id ? null : row.id);
                            }}
                          >
                            <Link2 className="size-4" aria-hidden />
                          </Button>
                        )}
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          aria-label={`Edit row ${row.rowNo}`}
                          disabled={!statement.editable}
                          onClick={(e) => {
                            e.stopPropagation();
                            choose(row);
                            setEditing(editing === row.id ? null : row.id);
                          }}
                        >
                          <Pencil className="size-4" aria-hidden />
                        </Button>
                      </div>
                    </td>
                  </tr>
                  {paying === row.id && (
                    <tr className="border-b bg-muted/30">
                      <td colSpan={columns} className="p-0">
                        {/* As wide as the visible part of the table, however wide it scrolls. */}
                        <div className="sticky left-0 w-[100cqw] px-4 py-2">
                          <PaymentLinks side="txn" id={row.id} onChanged={onReload} />
                        </div>
                      </td>
                    </tr>
                  )}
                  {editing === row.id && (
                    <tr className="border-b bg-muted/30">
                      <td colSpan={columns} className="p-0">
                        <div className="sticky left-0 w-[100cqw] px-4 py-2">
                          <RowEditor
                            key={`${row.id}:${row.debit}:${row.credit}:${row.balance}`}
                            statementId={statement.id}
                            row={row}
                            currency={currency}
                            onCancel={() => setEditing(null)}
                            onSaved={(next) => {
                              setEditing(null);
                              onSaved(next);
                            }}
                          />
                        </div>
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function RowEditor({
  statementId,
  row,
  currency,
  onCancel,
  onSaved,
}: {
  statementId: string;
  row: StatementRow;
  currency: string | null;
  onCancel: () => void;
  onSaved: (s: Statement) => void;
}) {
  const [saved] = useState<RowForm>(() => rowForm(row));
  const [form, setForm] = useState<RowForm>(saved);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = (field: keyof RowForm, value: string) => setForm((f) => ({ ...f, [field]: value }));

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    const invalid = rowFormError(form);
    if (invalid) {
      setError(invalid);
      return;
    }
    setSaving(true);
    setError(null);
    const result = await callApi<unknown>(
      "PUT",
      `/statements/${encodeURIComponent(statementId)}/transactions/${encodeURIComponent(row.id)}`,
      toRowBody(form),
    );
    setSaving(false);
    const next = result.ok ? parseStatement(result.data) : null;
    if (!next) {
      setError(
        result.ok ? "Saved, but couldn't show the result. Reload the page." : result.message,
      );
      return;
    }
    onSaved(next);
  };

  const field = (name: keyof RowForm, label: string, numeric = false, type = "text") => {
    const id = `row-${row.rowNo}-${name}`;
    return (
      <div className="flex flex-col gap-field">
        <Label htmlFor={id}>{label}</Label>
        <Input
          id={id}
          type={type}
          inputMode={numeric ? "decimal" : undefined}
          className={numeric ? "tabular-nums" : undefined}
          value={form[name]}
          onChange={(e) => set(name, e.target.value)}
        />
      </div>
    );
  };

  return (
    <form
      onSubmit={(e) => void save(e)}
      className="flex flex-col gap-4"
      data-testid="row-editor"
      onClick={(e) => e.stopPropagation()}
    >
      {/* By the table's width, not the screen's: beside the document it is half the screen. */}
      <div className="grid grid-cols-2 gap-4 @lg:grid-cols-4">
        {field("date", "Date", false, "date")}
        {field("debit", currency ? `Debit (${currency})` : "Debit", true)}
        {field("credit", currency ? `Credit (${currency})` : "Credit", true)}
        {field("balance", "Balance", true)}
        <div className="col-span-2 @lg:col-span-4">{field("description", "Description")}</div>
      </div>
      <div className="flex items-center gap-2">
        <Button type="submit" disabled={saving || !isDirty(form, saved)} data-testid="row-save">
          {saving ? "Saving…" : "Save row"}
        </Button>
        <Button type="button" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
      </div>
    </form>
  );
}
