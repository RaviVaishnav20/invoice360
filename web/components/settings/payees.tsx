"use client";

import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Loader2, Pencil, Plus, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { callApi } from "@/lib/api";
import {
  MAX_NAME,
  MAX_PATTERN,
  PAYEES_PATH,
  PAYEE_KINDS,
  PAYEE_KIND_LABELS,
  countsByDefault,
  emptyPayeeForm,
  parsePayee,
  parsePayees,
  payeeDetails,
  payeeForm,
  payeeFormError,
  toPayeeBody,
  type Payee,
  type PayeeForm as Form,
  type PayeeKind,
} from "@/lib/payees";
import { useHydrated } from "@/lib/use-hydrated";

/** The form is closed, adding a payee, or editing one. */
type Editing = null | "new" | Payee;

/**
 * Settings → Payees (S-27.3): the people and businesses money is sent to, and whether it counts
 * as spending under "Transfers to others". "Not mine" on a transfer adds its payee here.
 */
export function PayeesSettings() {
  const [payees, setPayees] = useState<Payee[] | null>(null);
  const [editing, setEditing] = useState<Editing>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const result = await callApi<unknown>("GET", PAYEES_PATH);
    if (result.ok) setPayees(parsePayees(result.data));
    else setError(result.message);
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loads once on mount
    void load();
  }, [load]);

  async function toggle(p: Payee) {
    setError(null);
    const body = toPayeeBody({ ...payeeForm(p), countsAsSpend: !p.countsAsSpend });
    const result = await callApi<unknown>("PUT", `${PAYEES_PATH}/${p.id}`, body);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    const saved = parsePayee(result.data);
    if (saved) setPayees((list) => list?.map((x) => (x.id === saved.id ? saved : x)) ?? list);
  }

  async function remove(p: Payee) {
    if (!window.confirm(`Delete ${p.name}? Money sent to them will count as spending.`)) return;
    setError(null);
    const result = await callApi<unknown>("DELETE", `${PAYEES_PATH}/${p.id}`);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    if (editing !== null && editing !== "new" && editing.id === p.id) setEditing(null);
    void load();
  }

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted-foreground">
        Money sent to others counts as spending under Transfers to others. Switch it off for a payee
        to leave their transfers out.
      </p>

      {payees === null ? (
        <div aria-busy="true" className="h-10 animate-pulse rounded-lg bg-muted" />
      ) : payees.length === 0 ? (
        <p className="text-sm text-muted-foreground">No payees yet.</p>
      ) : (
        <ul aria-label="Payees" className="flex flex-col divide-y rounded-lg border">
          {payees.map((p) => (
            <li key={p.id} className="flex items-center justify-between gap-3 px-3 py-2">
              <div className="min-w-0">
                <p className="truncate text-sm font-medium">{p.name}</p>
                <p className="truncate text-xs text-muted-foreground">{payeeDetails(p)}</p>
              </div>
              <div className="flex shrink-0 items-center gap-1">
                <label className="flex h-7 items-center gap-1.5 px-2.5 text-[0.8rem] font-medium">
                  <input
                    type="checkbox"
                    className="size-4 accent-primary"
                    checked={p.countsAsSpend}
                    onChange={() => void toggle(p)}
                    aria-label={`Count money sent to ${p.name} as spending`}
                  />
                  <span className="max-sm:sr-only">Counts</span>
                </label>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    setError(null);
                    setEditing(p);
                  }}
                  aria-label={`Edit ${p.name}`}
                >
                  <Pencil aria-hidden />
                  <span className="max-sm:sr-only">Edit</span>
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => void remove(p)}
                  aria-label={`Delete ${p.name}`}
                >
                  <Trash2 aria-hidden />
                  <span className="max-sm:sr-only">Delete</span>
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}

      {editing === null ? (
        <div>
          <Button
            type="button"
            variant="outline"
            disabled={payees === null}
            onClick={() => {
              setError(null);
              setEditing("new");
            }}
          >
            <Plus aria-hidden />
            Add payee
          </Button>
        </div>
      ) : (
        <PayeeForm
          key={editing === "new" ? "new" : editing.id}
          editing={editing === "new" ? null : editing}
          onCancel={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            void load();
          }}
        />
      )}

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}

function PayeeForm({
  editing,
  onCancel,
  onSaved,
}: {
  editing: Payee | null;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const id = useId();
  const hydrated = useHydrated();
  const formRef = useRef<HTMLFormElement>(null);
  const [form, setForm] = useState<Form>(editing ? payeeForm(editing) : emptyPayeeForm());
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  useEffect(() => {
    formRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, []);

  const title = editing ? `Edit ${editing.name}` : "Add payee";

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const problem = payeeFormError(form);
    if (problem) {
      setError(problem);
      return;
    }
    setPending(true);
    setError(null);
    const body = toPayeeBody(form);
    const result = editing
      ? await callApi<unknown>("PUT", `${PAYEES_PATH}/${editing.id}`, body)
      : await callApi<unknown>("POST", PAYEES_PATH, body);
    setPending(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    onSaved();
  }

  return (
    <form
      ref={formRef}
      onSubmit={onSubmit}
      noValidate
      aria-label={title}
      className="flex flex-col gap-4 rounded-lg border p-3"
    >
      <p className="text-sm font-medium">{title}</p>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="flex flex-col gap-2">
          <Label htmlFor={`${id}-name`}>Name</Label>
          <Input
            id={`${id}-name`}
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
            placeholder="Rahul Kumar"
            maxLength={MAX_NAME}
            autoComplete="off"
          />
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor={`${id}-kind`}>Who</Label>
          <NativeSelect
            id={`${id}-kind`}
            value={form.kind}
            onChange={(e) => {
              const kind = e.target.value as PayeeKind;
              setForm({ ...form, kind, countsAsSpend: countsByDefault(kind) });
            }}
          >
            {PAYEE_KINDS.map((k) => (
              <option key={k} value={k}>
                {PAYEE_KIND_LABELS[k]}
              </option>
            ))}
          </NativeSelect>
        </div>
        <div className="flex flex-col gap-2 sm:col-span-2">
          <Label htmlFor={`${id}-pattern`}>Matches (optional)</Label>
          <Input
            id={`${id}-pattern`}
            value={form.pattern}
            onChange={(e) => setForm({ ...form, pattern: e.target.value })}
            placeholder="Words in the description, or a UPI ID like rahul@okhdfc"
            maxLength={MAX_PATTERN}
            autoComplete="off"
          />
          <p className="text-xs text-muted-foreground">Leave it empty to match the name.</p>
        </div>
        <label className="flex items-center gap-2 text-sm sm:col-span-2">
          <input
            type="checkbox"
            className="size-4 accent-primary"
            checked={form.countsAsSpend}
            onChange={(e) => setForm({ ...form, countsAsSpend: e.target.checked })}
          />
          Count money sent to them as spending
        </label>
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      <div className="flex gap-2">
        <Button type="submit" disabled={pending || !hydrated}>
          {pending && <Loader2 className="animate-spin" aria-hidden />}
          Save
        </Button>
        <Button type="button" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
