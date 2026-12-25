"use client";

import { useEffect, useState } from "react";

import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import {
  ACCOUNTS_PATH,
  accountChoice,
  accountChoices,
  parseAccounts,
  type Account,
} from "@/lib/accounts";
import { callApi } from "@/lib/api";
import {
  paidWithBody,
  paidWithPath,
  parseInvoiceDetail,
  type InvoiceDetail,
} from "@/lib/invoice-detail";

/**
 * "Paid with" (S-34.9), inside the invoice's payments panel: the card or account that paid an
 * invoice no statement row is linked to yet. "Paid from" then counts it there, and payment matching looks for its row in that
 * account's statements. Saved as soon as it is picked. Hidden when the user has no accounts.
 */
export function PaidWithPicker({
  detail,
  onChanged,
}: {
  detail: InvoiceDetail;
  onChanged: (next: InvoiceDetail) => void;
}) {
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", ACCOUNTS_PATH).then((result) => {
      if (live) setAccounts(result.ok ? parseAccounts(result.data) : []);
    });
    return () => {
      live = false;
    };
  }, []);

  const choices = accountChoices(accounts ?? [], detail.paidAccountId);
  if (choices.length === 0) return null;

  async function pick(accountId: string) {
    setSaving(true);
    setError(null);
    const result = await callApi<unknown>("PUT", paidWithPath(detail.id), paidWithBody(accountId));
    setSaving(false);
    const next = result.ok ? parseInvoiceDetail(result.data) : null;
    if (!next) {
      setError(result.ok ? "Saved. Reload the page to see it." : result.message);
      return;
    }
    onChanged(next);
  }

  return (
    <div className="flex flex-col gap-1.5" data-testid="paid-with-picker">
      <Label htmlFor="invoice-paid-with" className="text-muted-foreground">
        Not on a statement yet? Pick the card or account that paid it.
      </Label>
      <div className="flex flex-wrap items-center gap-2">
        <NativeSelect
          id="invoice-paid-with"
          className="w-auto min-w-56"
          value={detail.paidAccountId ?? ""}
          disabled={saving}
          onChange={(e) => void pick(e.target.value)}
        >
          <option value="">Not set</option>
          {choices.map((a) => (
            <option key={a.id} value={a.id}>
              {accountChoice(a)}
            </option>
          ))}
        </NativeSelect>
        {error && (
          <span role="alert" className="text-destructive">
            {error}
          </span>
        )}
      </div>
    </div>
  );
}
