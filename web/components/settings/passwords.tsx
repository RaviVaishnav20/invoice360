"use client";

import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { KeyRound, Loader2, Plus, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { ACCOUNTS_PATH, accountName, parseAccounts, type Account } from "@/lib/accounts";
import { callApi } from "@/lib/api";
import { timeAgo } from "@/lib/notifications";
import {
  MAX_HINT,
  MAX_PASSWORD,
  PASSWORDS_PATH,
  accountBanks,
  parsePasswords,
  passwordName,
  passwordProblem,
  secretBody,
  targetBody,
  targetOf,
  type SavedPassword,
} from "@/lib/passwords";
import { useHydrated } from "@/lib/use-hydrated";

/** The form is closed, adding a password, or replacing one. */
type Editing = null | "new" | SavedPassword;

const OTHER = "other";

/**
 * Settings → Statement passwords (S-24.2): save, replace and delete the passwords bank statements
 * open with. Write-only: once saved, a password is never shown again, only its hint.
 */
export function PasswordsSettings() {
  const [saved, setSaved] = useState<SavedPassword[] | null>(null);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [editing, setEditing] = useState<Editing>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadedAt, setLoadedAt] = useState(0);

  const load = useCallback(async () => {
    const [passwords, accountList] = await Promise.all([
      callApi<unknown>("GET", PASSWORDS_PATH),
      callApi<unknown>("GET", ACCOUNTS_PATH),
    ]);
    if (accountList.ok) setAccounts(parseAccounts(accountList.data));
    if (passwords.ok) {
      setSaved(parsePasswords(passwords.data));
      setLoadedAt(Date.now());
    } else setError(passwords.message);
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loads once on mount
    void load();
  }, [load]);

  async function remove(item: SavedPassword) {
    const name = passwordName(item, accounts);
    if (!window.confirm(`Delete the password for ${name}? Its statements will ask for it again.`))
      return;
    setError(null);
    const result = await callApi<unknown>("DELETE", `${PASSWORDS_PATH}/${item.id}`);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    if (editing !== null && editing !== "new" && editing.id === item.id) setEditing(null);
    void load();
  }

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted-foreground">
        Save the password your bank&apos;s statements open with. It&apos;s stored encrypted and
        never shown again.
      </p>

      {saved === null ? (
        <div aria-busy="true" className="h-10 animate-pulse rounded-lg bg-muted" />
      ) : saved.length === 0 ? (
        <p className="text-sm text-muted-foreground">No passwords saved.</p>
      ) : (
        <ul aria-label="Statement passwords" className="flex flex-col divide-y rounded-lg border">
          {saved.map((item) => {
            const name = passwordName(item, accounts);
            const details = [
              item.askEveryTime ? "Ask every time" : "Saved",
              item.hint ? `Hint: ${item.hint}` : null,
              item.lastUsedAt
                ? `Last used ${timeAgo(item.lastUsedAt, loadedAt) || "just now"}`
                : null,
            ].filter(Boolean);
            return (
              <li key={item.id} className="flex items-center justify-between gap-3 px-3 py-2">
                <div className="min-w-0">
                  <p className="truncate text-sm font-medium">{name}</p>
                  <p className="truncate text-xs text-muted-foreground">{details.join(" · ")}</p>
                </div>
                <div className="flex shrink-0 gap-1">
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => {
                      setError(null);
                      setEditing(item);
                    }}
                    aria-label={`Replace the password for ${name}`}
                  >
                    <KeyRound aria-hidden />
                    <span className="max-sm:sr-only">Replace</span>
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => remove(item)}
                    aria-label={`Delete the password for ${name}`}
                  >
                    <Trash2 aria-hidden />
                    <span className="max-sm:sr-only">Delete</span>
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {editing === null ? (
        <div>
          <Button
            type="button"
            variant="outline"
            disabled={saved === null}
            onClick={() => {
              setError(null);
              setEditing("new");
            }}
          >
            <Plus aria-hidden />
            Add password
          </Button>
        </div>
      ) : (
        <PasswordForm
          key={editing === "new" ? "new" : editing.id}
          replacing={editing === "new" ? null : editing}
          accounts={accounts}
          saved={saved ?? []}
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

function PasswordForm({
  replacing,
  accounts,
  saved,
  onCancel,
  onSaved,
}: {
  replacing: SavedPassword | null;
  accounts: readonly Account[];
  saved: readonly SavedPassword[];
  onCancel: () => void;
  onSaved: () => void;
}) {
  const id = useId();
  const hydrated = useHydrated();
  const formRef = useRef<HTMLFormElement>(null);
  // Accounts and banks that don't have a password yet.
  const freeAccounts = accounts.filter(
    (a) => a.status === "active" && !saved.some((s) => s.accountId === a.id),
  );
  const freeBanks = accountBanks(accounts).filter(
    (b) => !saved.some((s) => !s.accountId && s.bank.toLowerCase() === b.toLowerCase()),
  );
  const firstChoice = freeAccounts[0]
    ? `account:${freeAccounts[0].id}`
    : freeBanks[0]
      ? `bank:${freeBanks[0]}`
      : OTHER;
  const [choice, setChoice] = useState(firstChoice);
  const [askEveryTime, setAskEveryTime] = useState(replacing?.askEveryTime ?? false);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  useEffect(() => {
    formRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, []);

  const title = replacing
    ? `Replace the password for ${passwordName(replacing, accounts)}`
    : "Add password";

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const input = {
      password: String(form.get("statement_password") ?? ""),
      hint: String(form.get("hint") ?? ""),
      askEveryTime,
    };
    const problem = passwordProblem(input);
    if (problem) {
      setError(problem);
      return;
    }
    let body: Record<string, unknown> = secretBody(input);
    if (!replacing) {
      const target = targetOf(choice, String(form.get("bank") ?? ""));
      if (!target) {
        setError("Enter the bank.");
        return;
      }
      body = { ...targetBody(target), ...body };
    }
    setPending(true);
    setError(null);
    const result = replacing
      ? await callApi<unknown>("PUT", `${PASSWORDS_PATH}/${replacing.id}`, body)
      : await callApi<unknown>("POST", PASSWORDS_PATH, body);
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
        {!replacing && (
          <div className="flex flex-col gap-2 sm:col-span-2">
            <Label htmlFor={`${id}-for`}>For</Label>
            <NativeSelect
              id={`${id}-for`}
              value={choice}
              onChange={(e) => setChoice(e.target.value)}
            >
              {freeAccounts.length > 0 && (
                <optgroup label="One account or card">
                  {freeAccounts.map((a) => (
                    <option key={a.id} value={`account:${a.id}`}>
                      {accountName(a)}
                      {a.last4 ? ` ••${a.last4}` : ""}
                    </option>
                  ))}
                </optgroup>
              )}
              {freeBanks.length > 0 && (
                <optgroup label="All accounts at a bank">
                  {freeBanks.map((b) => (
                    <option key={b} value={`bank:${b}`}>
                      {b}
                    </option>
                  ))}
                </optgroup>
              )}
              <option value={OTHER}>Another bank</option>
            </NativeSelect>
          </div>
        )}
        {!replacing && choice === OTHER && (
          <div className="flex flex-col gap-2 sm:col-span-2">
            <Label htmlFor={`${id}-bank`}>Bank</Label>
            <Input
              id={`${id}-bank`}
              name="bank"
              placeholder="Emirates NBD"
              maxLength={100}
              autoComplete="off"
            />
          </div>
        )}
        <div className="flex flex-col gap-2">
          <Label htmlFor={`${id}-password`}>Password</Label>
          <Input
            id={`${id}-password`}
            name="statement_password"
            type="password"
            disabled={askEveryTime}
            maxLength={MAX_PASSWORD}
            // A statement password, not this app's: keep password managers out of it.
            autoComplete="off"
            data-1p-ignore
            data-lpignore="true"
          />
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor={`${id}-hint`}>Hint (optional)</Label>
          <Input
            id={`${id}-hint`}
            name="hint"
            defaultValue={replacing?.hint ?? ""}
            placeholder="Date of birth, DDMMYYYY"
            maxLength={MAX_HINT}
            autoComplete="off"
          />
        </div>
        <label className="flex items-center gap-2 text-sm sm:col-span-2">
          <input
            type="checkbox"
            className="size-4 accent-primary"
            checked={askEveryTime}
            onChange={(e) => setAskEveryTime(e.target.checked)}
          />
          Ask every time (don&apos;t save the password)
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
