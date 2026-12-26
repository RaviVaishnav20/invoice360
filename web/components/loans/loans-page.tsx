"use client";

import { useCallback, useEffect, useId, useState } from "react";
import Link from "next/link";
import { ArrowLeft, HandCoins, Loader2 } from "lucide-react";

import { LoanPaymentsChart } from "@/components/loans/loan-payments-chart";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { callApi } from "@/lib/api";
import { formatInvoiceDate } from "@/lib/invoices";
import {
  closedLine,
  editBody,
  gapLine,
  LOAN_KIND_LABELS,
  LOAN_KINDS,
  loanForm,
  loanMoney,
  loanName,
  LOANS_PATH,
  parseLoan,
  parseLoans,
  splitLoans,
  type Loan,
  type LoanEdit,
  type LoanForm,
  type LoanKind,
} from "@/lib/loans";

/**
 * Loans (S-34.19), under Accounts: the loans found in the user's bank statements. Each active loan
 * shows what was paid and what is left of the amount (before interest), the monthly payment, the
 * next payment and a chart of the payments; the user can edit it, merge it into another, or mark
 * it closed. When payments stopped short of the amount, it asks whether the loan is closed.
 * Closed loans are listed apart. Never shown during "view as".
 */
export function LoansPage() {
  const [loans, setLoans] = useState<Loan[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loads, setLoads] = useState(0);
  const reload = useCallback(() => setLoads((n) => n + 1), []);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", LOANS_PATH).then((result) => {
      if (!live) return;
      if (!result.ok) return setError(result.message);
      setError(null);
      setLoans(parseLoans(result.data));
    });
    return () => {
      live = false;
    };
  }, [loads]);

  const { active, closed } = splitLoans(loans ?? []);

  return (
    <div className="flex max-w-4xl flex-col gap-6">
      <div className="flex flex-col gap-2">
        <Link
          href="/accounts"
          className="flex items-center gap-1 self-start text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="size-4" aria-hidden />
          Accounts
        </Link>
        <h1 className="text-xl font-semibold">Loans</h1>
        <p className="text-sm text-muted-foreground">
          Found in your bank statements. Loan payments aren&apos;t counted as spending.
        </p>
      </div>

      {error ? (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      ) : loans === null ? (
        <div aria-busy="true" className="h-24 animate-pulse rounded-xl bg-muted" />
      ) : loans.length === 0 ? (
        <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed p-10 text-center">
          <HandCoins className="size-8 text-muted-foreground" aria-hidden />
          <p className="text-sm font-medium">No loans found</p>
          <p className="text-sm text-muted-foreground">
            Loans show here once a bank statement with a loan payment is read.
          </p>
        </div>
      ) : (
        <>
          {active.length > 0 && (
            <ul aria-label="Active loans" className="flex flex-col gap-3">
              {active.map((loan) => (
                <ActiveLoan key={loan.id} loan={loan} loans={loans} onChanged={reload} />
              ))}
            </ul>
          )}
          {closed.length > 0 && (
            <section className="flex flex-col gap-3" aria-labelledby="closed-loans">
              <h2 id="closed-loans" className="text-base font-semibold">
                Closed
              </h2>
              <ul aria-label="Closed loans" className="flex flex-col divide-y rounded-xl border">
                {closed.map((loan) => (
                  <ClosedLoan key={loan.id} loan={loan} onChanged={reload} />
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </div>
  );
}

async function patchLoan(id: string, body: LoanEdit): Promise<string | null> {
  const result = await callApi<unknown>("PATCH", `${LOANS_PATH}/${id}`, body);
  if (!result.ok) return result.message;
  return parseLoan(result.data) ? null : "Something went wrong. Try again.";
}

function Figure({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="font-medium tabular-nums">{value}</dd>
      {hint && <dd className="text-xs text-muted-foreground">{hint}</dd>}
    </div>
  );
}

type Mode = "view" | "edit" | "merge";

function ActiveLoan({
  loan,
  loans,
  onChanged,
}: {
  loan: Loan;
  loans: Loan[];
  onChanged: () => void;
}) {
  const [mode, setMode] = useState<Mode>("view");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function change(body: LoanEdit) {
    setBusy(true);
    setError(null);
    const failed = await patchLoan(loan.id, body);
    setBusy(false);
    if (failed) return setError(failed);
    onChanged();
  }

  const subtitle = [
    LOAN_KIND_LABELS[loan.kind],
    loan.startDate ? `since ${formatInvoiceDate(loan.startDate)}` : null,
    loan.rate ? `${loan.rate}% a year` : null,
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <li className="flex flex-col gap-4 rounded-xl border p-4" data-testid="loan">
      <div className="flex min-w-0 flex-col gap-1">
        <p className="truncate font-medium">{loanName(loan)}</p>
        <p className="truncate text-sm text-muted-foreground">{subtitle}</p>
      </div>

      {loan.needsCheck && (
        <div
          role="status"
          className="flex flex-col gap-2 rounded-lg border bg-muted/40 p-3 text-sm sm:flex-row sm:items-center sm:justify-between"
          data-testid="loan-check"
        >
          <p>{gapLine(loan)}. Is this loan closed?</p>
          <div className="flex gap-2">
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => void change({ status: "closed" })}
            >
              Yes, closed
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={() => void change({ still_active: true })}
            >
              Still paying
            </Button>
          </div>
        </div>
      )}

      <dl className="grid grid-cols-2 gap-x-6 gap-y-3 text-sm sm:grid-cols-4">
        <Figure
          label="Paid"
          value={loanMoney(loan, loan.paid, loan.paidAed)}
          hint={`${loan.payments} ${loan.payments === 1 ? "payment" : "payments"}`}
        />
        <Figure
          label="Left"
          value={loanMoney(loan, loan.left, loan.leftAed)}
          hint={loan.amount ? "Before interest" : "Add the amount to see this"}
        />
        <Figure
          label="Monthly payment"
          value={loanMoney(loan, loan.monthlyPayment, loan.monthlyPaymentAed)}
        />
        <Figure
          label="Next payment"
          value={loan.nextPayment ? formatInvoiceDate(loan.nextPayment) : "Not known"}
          hint={loan.amount ? `Of ${loanMoney(loan, loan.amount, loan.amountAed)}` : undefined}
        />
      </dl>

      <LoanPaymentsChart loan={loan} />

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      {mode === "edit" ? (
        <EditLoan loan={loan} onDone={() => setMode("view")} onSaved={onChanged} />
      ) : mode === "merge" ? (
        <MergeLoan loan={loan} loans={loans} onDone={() => setMode("view")} onMerged={onChanged} />
      ) : (
        <div className="flex flex-wrap gap-2">
          <Button type="button" size="sm" variant="outline" onClick={() => setMode("edit")}>
            Edit
          </Button>
          {loans.length > 1 && (
            <Button type="button" size="sm" variant="outline" onClick={() => setMode("merge")}>
              Merge into another loan
            </Button>
          )}
          {!loan.needsCheck && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => void change({ status: "closed" })}
            >
              {busy && <Loader2 className="animate-spin" aria-hidden />}
              Mark closed
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

function ClosedLoan({ loan, onChanged }: { loan: Loan; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function reopen() {
    setBusy(true);
    setError(null);
    const failed = await patchLoan(loan.id, { status: "active" });
    setBusy(false);
    if (failed) return setError(failed);
    onChanged();
  }

  return (
    <li
      className="flex flex-col gap-2 p-4 sm:flex-row sm:items-center sm:justify-between"
      data-testid="closed-loan"
    >
      <div className="flex min-w-0 flex-col gap-0.5">
        <p className="truncate font-medium">{loanName(loan)}</p>
        <p className="text-sm text-muted-foreground">
          {LOAN_KIND_LABELS[loan.kind]} · {closedLine(loan)}
        </p>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
      </div>
      <div className="flex items-center justify-between gap-3 sm:justify-end">
        <p className="text-sm tabular-nums">
          <span className="text-muted-foreground">Paid </span>
          {loanMoney(loan, loan.paid, loan.paidAed)}
        </p>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          disabled={busy}
          onClick={() => void reopen()}
        >
          Reopen
        </Button>
      </div>
    </li>
  );
}

function EditLoan({
  loan,
  onDone,
  onSaved,
}: {
  loan: Loan;
  onDone: () => void;
  onSaved: () => void;
}) {
  const [form, setForm] = useState<LoanForm>(() => loanForm(loan));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const id = useId();
  const set = (patch: Partial<LoanForm>) => setForm((now) => ({ ...now, ...patch }));

  async function save(event: React.FormEvent) {
    event.preventDefault();
    const checked = editBody(loan, form);
    if (!checked.ok) return setError(checked.message);
    if (Object.keys(checked.body).length === 0) return onDone();
    setSaving(true);
    setError(null);
    const failed = await patchLoan(loan.id, checked.body);
    setSaving(false);
    if (failed) return setError(failed);
    onDone();
    onSaved();
  }

  const field = "flex flex-col gap-1.5";
  return (
    <form
      onSubmit={(e) => void save(e)}
      className="flex flex-col gap-3 rounded-md border bg-muted/40 p-3"
      data-testid="edit-loan"
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <div className={field}>
          <Label htmlFor={`${id}-lender`}>Lender</Label>
          <Input
            id={`${id}-lender`}
            value={form.lender}
            maxLength={100}
            onChange={(e) => set({ lender: e.target.value })}
          />
        </div>
        <div className={field}>
          <Label htmlFor={`${id}-kind`}>Kind</Label>
          <NativeSelect
            id={`${id}-kind`}
            value={form.kind}
            onChange={(e) => set({ kind: e.target.value as LoanKind })}
          >
            {LOAN_KINDS.map((k) => (
              <option key={k} value={k}>
                {LOAN_KIND_LABELS[k]}
              </option>
            ))}
          </NativeSelect>
        </div>
        <div className={field}>
          <Label htmlFor={`${id}-amount`}>Amount borrowed ({loan.currency})</Label>
          <Input
            id={`${id}-amount`}
            inputMode="decimal"
            value={form.amount}
            onChange={(e) => set({ amount: e.target.value })}
          />
        </div>
        <div className={field}>
          <Label htmlFor={`${id}-monthly`}>Monthly payment ({loan.currency})</Label>
          <Input
            id={`${id}-monthly`}
            inputMode="decimal"
            value={form.monthlyPayment}
            onChange={(e) => set({ monthlyPayment: e.target.value })}
          />
        </div>
        <div className={field}>
          <Label htmlFor={`${id}-rate`}>Rate (% a year)</Label>
          <Input
            id={`${id}-rate`}
            inputMode="decimal"
            value={form.rate}
            onChange={(e) => set({ rate: e.target.value })}
          />
        </div>
        <div className={field}>
          <Label htmlFor={`${id}-start`}>Started</Label>
          <Input
            id={`${id}-start`}
            type="date"
            value={form.startDate}
            onChange={(e) => set({ startDate: e.target.value })}
          />
        </div>
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={saving}>
          {saving && <Loader2 className="animate-spin" aria-hidden />}
          Save
        </Button>
        <Button type="button" size="sm" variant="ghost" disabled={saving} onClick={onDone}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function MergeLoan({
  loan,
  loans,
  onDone,
  onMerged,
}: {
  loan: Loan;
  loans: Loan[];
  onDone: () => void;
  onMerged: () => void;
}) {
  const targets = loans.filter((l) => l.id !== loan.id);
  const [into, setInto] = useState("");
  const [merging, setMerging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const selectId = useId();

  async function confirm() {
    setMerging(true);
    setError(null);
    const result = await callApi<unknown>("POST", `${LOANS_PATH}/${loan.id}/merge`, { into });
    setMerging(false);
    if (!result.ok) return setError(result.message);
    onDone();
    onMerged();
  }

  return (
    <fieldset
      className="flex flex-col gap-3 rounded-md border bg-muted/40 p-3"
      data-testid="merge-loan"
    >
      <legend className="sr-only">Merge {loanName(loan)} into another loan</legend>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={selectId}>Keep this loan</Label>
        <NativeSelect
          id={selectId}
          value={into}
          onChange={(e) => setInto(e.target.value)}
          disabled={merging}
        >
          <option value="">Choose a loan</option>
          {targets.map((l) => (
            <option key={l.id} value={l.id}>
              {loanName(l)}
              {l.monthlyPayment ? ` · ${loanMoney(l, l.monthlyPayment, l.monthlyPaymentAed)}` : ""}
              {l.status === "closed" ? " · closed" : ""}
            </option>
          ))}
        </NativeSelect>
      </div>
      <p className="text-sm text-muted-foreground">
        Its payments move to the loan you keep, and {loanName(loan)} is removed.
      </p>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      <div className="flex gap-2">
        <Button
          type="button"
          size="sm"
          variant="destructive"
          disabled={!into || merging}
          onClick={() => void confirm()}
        >
          {merging && <Loader2 className="animate-spin" aria-hidden />}
          Merge
        </Button>
        <Button type="button" size="sm" variant="ghost" disabled={merging} onClick={onDone}>
          Cancel
        </Button>
      </div>
    </fieldset>
  );
}
