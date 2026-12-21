"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ChevronLeft } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { useViewAs } from "@/components/shell/view-as";
import { DocumentViewer } from "@/components/viewer/document-viewer";
import { callApi } from "@/lib/api";
import {
  FEE_PERIODS,
  FIELD_LABELS,
  SERVICES,
  contractTitle,
  contractUntil,
  formFromContract,
  formatFee,
  formatTerm,
  isDirty,
  parseContract,
  toEditBody,
  type Contract,
  type ContractForm,
  type FormField,
} from "@/lib/contracts";
import { formatDay } from "@/lib/fx-rates";
import { openUrl, parseDocumentDetail, viewSource, type ViewerDocument } from "@/lib/viewer";

/**
 * One service contract (S-21.4): its document on the left, and its terms on the right to check
 * and fix. Saving records each change. A contract is never counted as spending.
 */
export function ContractDetail() {
  const { id: contractId } = useParams<{ id: string }>();
  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-3">
        <Link
          href="/recurring"
          className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
        >
          <ChevronLeft className="size-4" aria-hidden />
          Back to recurring
        </Link>
      </div>
      <ContractView contractId={contractId} />
    </div>
  );
}

function ContractView({ contractId }: { contractId: string }) {
  const [contract, setContract] = useState<Contract | null>(null);
  const [doc, setDoc] = useState<ViewerDocument | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  // Bumped on every save, so the form starts again from the saved values.
  const [version, setVersion] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  const viewingAs = useViewAs() !== null;

  useEffect(() => {
    if (viewingAs) return;
    let live = true;
    void callApi<unknown>("GET", `/contracts/${encodeURIComponent(contractId)}`).then(
      async (result) => {
        if (!live) return;
        const parsed = result.ok ? parseContract(result.data) : null;
        if (!parsed) {
          setLoadError(result.ok ? "Couldn't open this contract." : result.message);
          return;
        }
        setContract(parsed);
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
  }, [contractId, viewingAs]);

  if (viewingAs) {
    return (
      <p className="text-sm text-muted-foreground">
        A contract&apos;s document and terms are private to its owner.
      </p>
    );
  }
  if (loadError) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {loadError}
      </p>
    );
  }
  if (!contract) return <div aria-busy="true" className="h-96 animate-pulse rounded-lg bg-muted" />;
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <section
        aria-label="Document"
        className="flex h-[70vh] min-h-96 flex-col overflow-hidden rounded-lg border lg:sticky lg:top-4"
      >
        {doc ? (
          <DocumentViewer source={viewSource(doc)} openUrl={openUrl(doc)} />
        ) : (
          <div aria-busy="true" className="m-4 flex-1 animate-pulse rounded-lg bg-muted" />
        )}
      </section>
      <ContractEditor
        key={`${contract.id}:${version}`}
        contract={contract}
        notice={notice}
        onSaved={(next) => {
          setContract(next);
          setVersion((v) => v + 1);
          setNotice("Saved.");
        }}
      />
    </div>
  );
}

function ContractEditor({
  contract,
  notice,
  onSaved,
}: {
  contract: Contract;
  notice: string | null;
  onSaved: (contract: Contract) => void;
}) {
  const [saved] = useState<ContractForm>(() => formFromContract(contract));
  const [form, setForm] = useState<ContractForm>(saved);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dirty = isDirty(form, saved);
  const until = contractUntil(contract.endDate);
  const editable = contract.documentStatus === "processed";

  const set = (field: FormField, value: string) => setForm((f) => ({ ...f, [field]: value }));

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    setSaving(true);
    setError(null);
    const result = await callApi<unknown>(
      "PUT",
      `/contracts/${encodeURIComponent(contract.id)}`,
      toEditBody(form),
    );
    setSaving(false);
    const next = result.ok ? parseContract(result.data) : null;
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
      className="flex flex-col gap-4"
      data-testid="contract-form"
    >
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="min-w-0 truncate text-lg font-semibold" data-testid="contract-title">
          {contractTitle(contract)}
        </h1>
        <span className="rounded-full bg-muted px-2 py-0.5 text-xs text-muted-foreground">
          Contract
        </span>
        {contract.reviewed && <span className="text-xs text-muted-foreground">Reviewed</span>}
      </div>
      <div className="-mt-2 flex flex-col gap-0.5 text-sm" data-testid="contract-summary">
        <p className="font-medium">{formatFee(contract)}</p>
        {until && (
          <p>
            {until}
            {contract.endDateEstimated && (
              <span className="text-muted-foreground"> (from the start date and term)</span>
            )}
          </p>
        )}
        {!until && contract.minTermMonths === 0 && <p>{formatTerm(0)}</p>}
        {contract.noticeBy && (
          <p className="text-muted-foreground">
            Renews on its own. Give notice by {formatDay(contract.noticeBy)} to stop it.
          </p>
        )}
      </div>
      <p className="rounded-lg border bg-muted/40 px-4 py-3 text-sm" role="note">
        A contract isn&apos;t counted as spending. Its bills are.
      </p>

      <fieldset className="grid grid-cols-1 gap-3 sm:grid-cols-2" disabled={!editable}>
        <legend className="sr-only">Terms</legend>
        <TextField field="provider" form={form} onChange={set} />
        <SelectField field="service" options={SERVICES} form={form} onChange={set} />
        <TextField field="plan" form={form} onChange={set} />
        <TextField field="fee" form={form} onChange={set} numeric />
        <TextField field="currency" form={form} onChange={set} />
        <SelectField field="fee_period" options={FEE_PERIODS} form={form} onChange={set} />
        <TextField field="start_date" form={form} onChange={set} type="date" />
        <TextField field="min_term_months" form={form} onChange={set} numeric />
        <TextField field="end_date" form={form} onChange={set} type="date" />
        <TextField field="notice_days" form={form} onChange={set} numeric />
        <SelectField
          field="auto_renews"
          options={[
            ["yes", "Yes"],
            ["no", "No"],
          ]}
          form={form}
          onChange={set}
        />
        <TextField field="early_termination_fee" form={form} onChange={set} numeric />
        <TextField field="account_last4" form={form} onChange={set} numeric />
      </fieldset>

      <div className="flex items-center gap-3 border-t pt-3">
        <Button type="submit" disabled={!dirty || saving || !editable} data-testid="contract-save">
          {saving ? "Saving…" : "Save"}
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

function TextField({
  field,
  form,
  onChange,
  type = "text",
  numeric = false,
}: {
  field: FormField;
  form: ContractForm;
  onChange: (field: FormField, value: string) => void;
  type?: "text" | "date";
  numeric?: boolean;
}) {
  const id = `contract-${field}`;
  return (
    <div className="flex flex-col gap-1">
      <Label htmlFor={id}>{FIELD_LABELS[field]}</Label>
      <Input
        id={id}
        name={field}
        type={type}
        inputMode={numeric ? "decimal" : undefined}
        className={numeric ? "tabular-nums" : undefined}
        value={form[field]}
        onChange={(e) => onChange(field, e.target.value)}
      />
    </div>
  );
}

function SelectField({
  field,
  options,
  form,
  onChange,
}: {
  field: FormField;
  options: ReadonlyArray<readonly [string, string]>;
  form: ContractForm;
  onChange: (field: FormField, value: string) => void;
}) {
  const id = `contract-${field}`;
  return (
    <div className="flex flex-col gap-1">
      <Label htmlFor={id}>{FIELD_LABELS[field]}</Label>
      <NativeSelect
        id={id}
        name={field}
        value={form[field]}
        onChange={(e) => onChange(field, e.target.value)}
      >
        <option value="">Not shown</option>
        {options.map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </NativeSelect>
    </div>
  );
}
