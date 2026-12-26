"use client";

import { useEffect, useId, useState } from "react";
import { GitMerge, Loader2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import {
  mergeLines,
  mergeNotes,
  mergePath,
  mergePreviewPath,
  mergeTargets,
  parseMergePreview,
  type MergePreview,
} from "@/lib/account-merge";
import { accountChoice, accountName, parseAccount, type Account } from "@/lib/accounts";
import { callApi } from "@/lib/api";

type Preview = { keptId: string; preview: MergePreview } | { keptId: string; error: string };

/**
 * "Merge into another account" (S-34.18): pick the account to keep, see what will move to it
 * (statements, transactions, invoices paid from it, its saved password), and confirm. The merged
 * account is then deleted. Only accounts of the same currency and kind are offered; with none,
 * nothing is shown.
 */
export function MergeAccount({
  account,
  accounts,
  onMerged,
}: {
  account: Account;
  accounts: Account[];
  onMerged: (kept: Account) => void;
}) {
  const targets = mergeTargets(accounts, account);
  const [open, setOpen] = useState(false);
  const [keptId, setKeptId] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [merging, setMerging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const selectId = useId();

  useEffect(() => {
    if (!keptId) return;
    let live = true;
    void callApi<unknown>("GET", mergePreviewPath(account.id, keptId)).then((result) => {
      if (!live) return;
      setPreview(
        result.ok
          ? { keptId, preview: parseMergePreview(result.data) }
          : { keptId, error: result.message },
      );
    });
    return () => {
      live = false;
    };
  }, [account.id, keptId]);

  if (targets.length === 0) return null;

  function close() {
    setOpen(false);
    setKeptId("");
    setPreview(null);
    setError(null);
  }

  async function confirm() {
    setMerging(true);
    setError(null);
    const result = await callApi<unknown>("POST", mergePath(account.id), { into: keptId });
    setMerging(false);
    if (!result.ok) return setError(result.message);
    close();
    onMerged(parseAccount(result.data));
  }

  if (!open) {
    return (
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="self-start"
        onClick={() => setOpen(true)}
      >
        <GitMerge aria-hidden />
        Merge into another account
      </Button>
    );
  }

  const current = preview && preview.keptId === keptId ? preview : null;
  const kept = targets.find((a) => a.id === keptId);
  const lines = current && "preview" in current ? mergeLines(current.preview) : [];
  const notes = current && "preview" in current ? mergeNotes(current.preview) : [];

  return (
    <fieldset
      className="flex flex-col gap-3 rounded-md border bg-muted/40 p-3"
      data-testid="merge-account"
    >
      <legend className="sr-only">Merge {accountName(account)} into another account</legend>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={selectId}>Keep this account</Label>
        <NativeSelect
          id={selectId}
          value={keptId}
          onChange={(e) => {
            setKeptId(e.target.value);
            setError(null);
          }}
          disabled={merging}
        >
          <option value="">Choose an account</option>
          {targets.map((a) => (
            <option key={a.id} value={a.id}>
              {accountChoice(a)}
            </option>
          ))}
        </NativeSelect>
      </div>

      {kept && !current && (
        <p aria-busy="true" className="text-sm text-muted-foreground">
          Checking what will move…
        </p>
      )}
      {kept && current && "error" in current && (
        <p role="alert" className="text-sm text-destructive">
          {current.error}
        </p>
      )}
      {kept && current && "preview" in current && (
        <div className="flex flex-col gap-2 text-sm" data-testid="merge-preview">
          {lines.length > 0 ? (
            <>
              <p>Moves to {accountName(kept)}:</p>
              <ul className="list-disc pl-5">
                {lines.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            </>
          ) : (
            <p>Nothing to move.</p>
          )}
          {notes.map((note) => (
            <p key={note} className="text-muted-foreground">
              {note}
            </p>
          ))}
          <p className="text-muted-foreground">
            {accountName(account)} is then deleted. This can&apos;t be undone.
          </p>
        </div>
      )}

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
          disabled={!current || !("preview" in current) || merging}
          onClick={() => void confirm()}
        >
          {merging && <Loader2 className="animate-spin" aria-hidden />}
          Merge
        </Button>
        <Button type="button" size="sm" variant="ghost" disabled={merging} onClick={close}>
          Cancel
        </Button>
      </div>
    </fieldset>
  );
}
