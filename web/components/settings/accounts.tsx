"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Archive, ArchiveRestore, Loader2, Pencil, Plus } from "lucide-react";
import { useSearchParams } from "next/navigation";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import {
  ACCOUNTS_PATH,
  ACCOUNT_TYPES,
  BANK_SUGGESTIONS,
  MAX_TEXT,
  accountBody,
  accountDetail,
  accountName,
  accountProblem,
  defaultCurrency,
  isCard,
  parseAccount,
  parseAccounts,
  type Account,
  type AccountInput,
  type AccountType,
} from "@/lib/accounts";
import { callApi } from "@/lib/api";
import { COUNTRIES, CURRENCIES } from "@/lib/profile";
import { useHydrated } from "@/lib/use-hydrated";

/** The form is closed, adding a new account, or editing one. */
type Editing = null | "new" | Account;

/**
 * Settings → Accounts and cards (S-24.1): add, edit, archive and restore. Only the last 4 digits
 * of a number are taken; the full number is refused here and by the API. `?edit=<id>` opens that
 * account's edit form (the Accounts tab links here after a merge, S-34.18).
 */
export function AccountsSettings({ homeCountry }: { homeCountry: string | null }) {
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [editing, setEditing] = useState<Editing>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const result = await callApi<unknown>("GET", ACCOUNTS_PATH);
    if (result.ok) setAccounts(parseAccounts(result.data));
    else setError(result.message);
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loads once on mount
    void load();
  }, [load]);

  async function setStatus(account: Account, status: "active" | "archived") {
    setError(null);
    const result = await callApi<unknown>(
      "PUT",
      `${ACCOUNTS_PATH}/${account.id}`,
      accountBody(account, status),
    );
    if (!result.ok) {
      setError(result.message);
      return;
    }
    if (editing !== null && editing !== "new" && editing.id === account.id) setEditing(null);
    void load();
  }

  // `?edit=<id>` opens that account's form once, when the accounts have loaded.
  const editId = useSearchParams().get("edit");
  const [editedFor, setEditedFor] = useState<string | null>(null);
  if (editId && editId !== editedFor && accounts !== null) {
    setEditedFor(editId);
    const found = accounts.find((a) => a.id === editId && a.status === "active");
    if (found) setEditing(found);
  }

  const active = accounts?.filter((a) => a.status === "active") ?? [];
  const archived = accounts?.filter((a) => a.status === "archived") ?? [];

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted-foreground">
        Add the accounts and cards your statements come from. Only the last 4 digits are kept.
      </p>

      {accounts === null ? (
        <div aria-busy="true" className="h-10 animate-pulse rounded-lg bg-muted" />
      ) : active.length === 0 ? (
        <p className="text-sm text-muted-foreground">No accounts yet.</p>
      ) : (
        <ul aria-label="Accounts" className="flex flex-col divide-y rounded-lg border">
          {active.map((a) => (
            <AccountRow key={a.id} account={a}>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => {
                  setError(null);
                  setEditing(a);
                }}
                aria-label={`Edit ${accountName(a)}`}
              >
                <Pencil aria-hidden />
                <span className="max-sm:sr-only">Edit</span>
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setStatus(a, "archived")}
                aria-label={`Archive ${accountName(a)}`}
              >
                <Archive aria-hidden />
                <span className="max-sm:sr-only">Archive</span>
              </Button>
            </AccountRow>
          ))}
        </ul>
      )}

      {archived.length > 0 && (
        <details className="group">
          <summary className="cursor-pointer text-sm text-muted-foreground">
            Archived ({archived.length})
          </summary>
          <ul
            aria-label="Archived accounts"
            className="mt-2 flex flex-col divide-y rounded-lg border"
          >
            {archived.map((a) => (
              <AccountRow key={a.id} account={a} muted>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => setStatus(a, "active")}
                  aria-label={`Restore ${accountName(a)}`}
                >
                  <ArchiveRestore aria-hidden />
                  <span className="max-sm:sr-only">Restore</span>
                </Button>
              </AccountRow>
            ))}
          </ul>
        </details>
      )}

      {editing === null ? (
        <div>
          <Button
            type="button"
            variant="outline"
            onClick={() => {
              setError(null);
              setEditing("new");
            }}
          >
            <Plus aria-hidden />
            Add account or card
          </Button>
        </div>
      ) : (
        <AccountForm
          // A fresh form for each account opened.
          key={editing === "new" ? "new" : editing.id}
          account={editing === "new" ? null : editing}
          homeCountry={homeCountry}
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

function AccountRow({
  account,
  muted = false,
  children,
}: {
  account: Account;
  muted?: boolean;
  children: React.ReactNode;
}) {
  return (
    <li className="flex items-center justify-between gap-3 px-3 py-2">
      <div className={muted ? "min-w-0 text-muted-foreground" : "min-w-0"}>
        <p className="truncate text-sm font-medium">{accountName(account)}</p>
        <p className="truncate text-xs text-muted-foreground">
          {account.bank} · {accountDetail(account)}
          {account.cardMember ? ` · ${account.cardMember}` : ""}
        </p>
      </div>
      <div className="flex shrink-0 gap-1">{children}</div>
    </li>
  );
}

/** What a new account's form starts with: a transfer's prompt (S-34.8) starts with a savings
 * account at the bank its description names. */
export type AccountDefaults = {
  type?: AccountType;
  country?: string | null;
  bank?: string | null;
  last4?: string | null;
};

/** Add or edit one account. Also used inside a transfer's "Which account?" (S-34.8). */
export function AccountForm({
  account,
  homeCountry,
  defaults = {},
  formId = "new",
  onCancel,
  onSaved,
}: {
  account: Account | null;
  homeCountry: string | null;
  defaults?: AccountDefaults;
  /** Keeps field ids unique when several forms could be on one page. */
  formId?: string;
  onCancel: () => void;
  onSaved: (saved: Account) => void;
}) {
  const startCountry = account?.country ?? defaults.country ?? (homeCountry === "IN" ? "IN" : "AE");
  const [type, setType] = useState<AccountType>(account?.type ?? defaults.type ?? "credit_card");
  const [country, setCountry] = useState(startCountry);
  const [currency, setCurrency] = useState(account?.currency ?? defaultCurrency(startCountry));
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const hydrated = useHydrated();
  const formRef = useRef<HTMLFormElement>(null);
  const id = account?.id ?? formId;

  useEffect(() => {
    formRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, []);
  const card = isCard(type);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const text = (name: string) => String(form.get(name) ?? "").trim();
    const input: AccountInput = {
      bank: text("bank"),
      country,
      type,
      last4: text("last4") || null,
      currency,
      nickname: text("nickname") || null,
      card_member: card ? text("card_member") || null : null,
    };
    const problem = accountProblem(input);
    if (problem) {
      setError(problem);
      return;
    }
    setPending(true);
    setError(null);
    const result = account
      ? await callApi<unknown>("PUT", `${ACCOUNTS_PATH}/${account.id}`, {
          ...input,
          status: account.status,
        })
      : await callApi<unknown>("POST", ACCOUNTS_PATH, input);
    setPending(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    onSaved(parseAccount(result.data));
  }

  return (
    <form
      ref={formRef}
      onSubmit={onSubmit}
      noValidate
      aria-label={account ? `Edit ${accountName(account)}` : "Add account or card"}
      className="flex flex-col gap-4 rounded-lg border p-3"
    >
      <p className="text-sm font-medium">
        {account ? `Edit ${accountName(account)}` : "Add account or card"}
      </p>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="flex flex-col gap-2">
          <Label htmlFor={`account-type-${id}`}>Type</Label>
          <NativeSelect
            id={`account-type-${id}`}
            value={type}
            onChange={(e) => setType(e.target.value as AccountType)}
          >
            {ACCOUNT_TYPES.map((t) => (
              <option key={t.value} value={t.value}>
                {t.label}
              </option>
            ))}
          </NativeSelect>
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor={`account-country-${id}`}>Country</Label>
          <NativeSelect
            id={`account-country-${id}`}
            value={country}
            onChange={(e) => {
              const next = e.target.value;
              // Follow the country while the currency is still the old country's usual one.
              if (currency === defaultCurrency(country)) setCurrency(defaultCurrency(next));
              setCountry(next);
            }}
          >
            {COUNTRIES.map((c) => (
              <option key={c.code} value={c.code}>
                {c.label}
              </option>
            ))}
          </NativeSelect>
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor={`account-bank-${id}`}>{type === "wallet" ? "Provider" : "Bank"}</Label>
          <Input
            id={`account-bank-${id}`}
            name="bank"
            list={`account-banks-${id}`}
            defaultValue={account?.bank ?? defaults.bank ?? ""}
            placeholder={country === "IN" ? "HDFC Bank" : "Emirates NBD"}
            maxLength={MAX_TEXT}
            autoComplete="off"
          />
          <datalist id={`account-banks-${id}`}>
            {(BANK_SUGGESTIONS[country] ?? []).map((b) => (
              <option key={b} value={b} />
            ))}
          </datalist>
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor={`account-last4-${id}`}>
            Last 4 digits{type === "wallet" ? " (optional)" : ""}
          </Label>
          <Input
            id={`account-last4-${id}`}
            name="last4"
            defaultValue={account?.last4 ?? defaults.last4 ?? ""}
            placeholder="4821"
            inputMode="numeric"
            autoComplete="off"
            // No maxLength: a pasted full number would be cut to its first 4 digits and saved.
          />
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor={`account-currency-${id}`}>Currency</Label>
          <NativeSelect
            id={`account-currency-${id}`}
            value={currency}
            onChange={(e) => setCurrency(e.target.value)}
          >
            {CURRENCIES.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </NativeSelect>
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor={`account-nickname-${id}`}>Nickname (optional)</Label>
          <Input
            id={`account-nickname-${id}`}
            name="nickname"
            defaultValue={account?.nickname ?? ""}
            placeholder={card ? "ENBD Visa" : "HDFC Savings"}
            maxLength={MAX_TEXT}
            autoComplete="off"
          />
        </div>
        {card && (
          <div className="flex flex-col gap-2">
            <Label htmlFor={`account-member-${id}`}>Name on card (optional)</Label>
            <Input
              id={`account-member-${id}`}
              name="card_member"
              defaultValue={account?.cardMember ?? ""}
              maxLength={MAX_TEXT}
              autoComplete="off"
            />
          </div>
        )}
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      <div className="flex gap-2">
        <Button type="submit" disabled={pending || !hydrated}>
          {pending && <Loader2 className="animate-spin" aria-hidden />}
          {account ? "Save" : "Add"}
        </Button>
        <Button type="button" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
