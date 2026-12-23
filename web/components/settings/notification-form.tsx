"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

import { callApi } from "@/lib/api";
import type { CurrentUser } from "@/lib/user";
import { useHydrated } from "@/lib/use-hydrated";

type Preference =
  | "notify_warranty_expiry"
  | "notify_return_window"
  | "notify_contract_end"
  | "notify_missing_invoice"
  | "notify_card_due";

const OPTIONS: { key: Preference; label: string; hint: string }[] = [
  {
    key: "notify_warranty_expiry",
    label: "Warranty ending",
    hint: "30 days before an item's warranty ends.",
  },
  {
    key: "notify_return_window",
    label: "Return window closing",
    hint: "2 days before the last day to return an item.",
  },
  {
    key: "notify_contract_end",
    label: "Contract end and notice dates",
    hint: "30 days before a contract's minimum term ends, and a week before its notice deadline.",
  },
  {
    key: "notify_missing_invoice",
    label: "Missing invoices",
    hint: "When an electronics or appliance purchase on a statement has no invoice after a week.",
  },
  {
    key: "notify_card_due",
    label: "Card payment due",
    hint: "3 days before a credit card's payment is due, unless it's already paid.",
  },
];

/** Reminder preferences (S-20.3, S-21.4, S-28.3, S-29.2). Each switch saves as soon as it changes. */
export function NotificationForm({ user }: { user: CurrentUser }) {
  const router = useRouter();
  const hydrated = useHydrated();
  const [values, setValues] = useState<Record<Preference, boolean>>({
    notify_warranty_expiry: user.notifyWarrantyExpiry,
    notify_return_window: user.notifyReturnWindow,
    notify_contract_end: user.notifyContractEnd,
    notify_missing_invoice: user.notifyMissingInvoice,
    notify_card_due: user.notifyCardDue,
  });
  const [pending, setPending] = useState<Preference | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  async function toggle(key: Preference, on: boolean) {
    setPending(key);
    setError(null);
    setSaved(false);
    setValues((v) => ({ ...v, [key]: on }));
    const result = await callApi("PATCH", "/auth/me", { [key]: on });
    setPending(null);
    if (!result.ok) {
      setValues((v) => ({ ...v, [key]: !on }));
      setError(result.message);
      return;
    }
    setSaved(true);
    router.refresh();
  }

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted-foreground">Remind me in the app when:</p>
      {OPTIONS.map((option) => (
        <label key={option.key} className="flex items-start gap-3">
          <input
            type="checkbox"
            name={option.key}
            className="mt-0.5 size-4 accent-foreground"
            checked={values[option.key]}
            disabled={!hydrated || pending !== null}
            onChange={(e) => toggle(option.key, e.target.checked)}
          />
          <span className="flex flex-col gap-0.5">
            <span className="text-sm font-medium">{option.label}</span>
            <span className="text-sm text-muted-foreground">{option.hint}</span>
          </span>
        </label>
      ))}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {saved && (
        <p role="status" className="text-sm text-muted-foreground">
          Saved.
        </p>
      )}
    </div>
  );
}
