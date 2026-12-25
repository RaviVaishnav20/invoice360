"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import { Loader2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { ACCOUNTS_PATH, accountName, parseAccounts, type Account } from "@/lib/accounts";
import { callApi } from "@/lib/api";
import {
  OTHER_BANK,
  attemptsAfter,
  initialChoice,
  passwordUrl,
  promptBody,
  promptProblem,
  triesLeft,
  type PasswordPrompt,
} from "@/lib/password-prompt";
import { MAX_HINT, MAX_PASSWORD, accountBanks } from "@/lib/passwords";
import { senderOf, type SourceEmail } from "@/lib/source-email";
import { useHydrated } from "@/lib/use-hydrated";
import { readFixReply, type ViewerDocument } from "@/lib/viewer";

/**
 * Asks for the password of a protected PDF that no saved password opens (S-24.3), with "Save for
 * this account or bank" and an optional hint. Five tries per document; the API counts them.
 */
export function PasswordPromptForm({
  documentId,
  prompt,
  sourceEmail = null,
  gmailAccount = null,
  onOpened,
  onTriesUsedUp,
}: {
  documentId: string;
  prompt: PasswordPrompt;
  /** The email it was imported from (S-34.2): its sender tells which bank's password it is. */
  sourceEmail?: SourceEmail | null;
  gmailAccount?: string | null;
  onOpened: (doc: ViewerDocument) => void;
  onTriesUsedUp: () => void;
}) {
  const id = useId();
  const hydrated = useHydrated();
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [save, setSave] = useState(false);
  const [choice, setChoice] = useState<string | null>(null);
  const [otherBank, setOtherBank] = useState("");
  const [left, setLeft] = useState(prompt.attemptsLeft);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", ACCOUNTS_PATH).then((result) => {
      if (!live) return;
      const list = result.ok ? parseAccounts(result.data) : [];
      const start = initialChoice(prompt, list);
      setAccounts(list);
      setChoice(start.choice);
      setOtherBank(start.otherBank);
      setSave(start.save);
    });
    return () => {
      live = false;
    };
  }, [prompt]);

  const active = (accounts ?? []).filter((a) => a.status === "active");
  const banks = accountBanks(accounts ?? []);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const input = {
      password: String(data.get("document_password") ?? ""),
      save,
      choice: choice ?? OTHER_BANK,
      otherBank,
      hint: String(data.get("hint") ?? ""),
    };
    const problem = promptProblem(input);
    if (problem) {
      setError(problem);
      return;
    }
    setPending(true);
    setError(null);
    const res = await fetch(`/api${passwordUrl(documentId)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(promptBody(input)),
      cache: "no-store",
    }).catch(() => null);
    if (res?.status === 401) {
      // eslint-disable-next-line @next/next/no-location-assign-relative-destination
      window.location.assign("/sign-in");
      return;
    }
    const result = readFixReply(res?.status ?? 0, res ? await res.json().catch(() => null) : null);
    setPending(false);
    if (result.ok) {
      onOpened(result.data);
      return;
    }
    // Clear the password field: a wrong one shouldn't stay on screen.
    const field = form.elements.namedItem("document_password");
    if (field instanceof HTMLInputElement) {
      field.value = "";
      field.focus();
    }
    const next = attemptsAfter(left, result.status, result.message);
    setLeft(next);
    setError(result.message);
    if (next === 0) onTriesUsedUp();
  }

  return (
    <form
      onSubmit={onSubmit}
      noValidate
      aria-label="Document password"
      data-testid="password-prompt"
      className="flex flex-col gap-3"
    >
      {(sourceEmail || prompt.bank) && (
        <dl
          data-testid="password-source"
          className="grid gap-x-3 gap-y-0.5 text-sm sm:grid-cols-[auto_1fr]"
        >
          {sourceEmail && senderOf(sourceEmail) && (
            <>
              <dt className="text-muted-foreground">From</dt>
              <dd className="min-w-0 break-words">{senderOf(sourceEmail)}</dd>
            </>
          )}
          {sourceEmail?.subject && (
            <>
              <dt className="text-muted-foreground">Subject</dt>
              <dd className="min-w-0 break-words">{sourceEmail.subject}</dd>
            </>
          )}
          {sourceEmail && gmailAccount && (
            <>
              <dt className="text-muted-foreground">Gmail</dt>
              <dd className="min-w-0 break-words">{gmailAccount}</dd>
            </>
          )}
          {prompt.bank && (
            <>
              <dt className="text-muted-foreground">Bank</dt>
              <dd data-testid="password-bank" className="min-w-0 break-words">
                Looks like {prompt.bank}
              </dd>
            </>
          )}
        </dl>
      )}
      <div className="flex flex-col gap-2">
        <Label htmlFor={`${id}-password`}>Password</Label>
        <Input
          id={`${id}-password`}
          name="document_password"
          type="password"
          maxLength={MAX_PASSWORD}
          autoFocus
          // The file's password, not this app's: keep password managers out of it.
          autoComplete="off"
          data-1p-ignore
          data-lpignore="true"
        />
        <p className="text-xs text-muted-foreground">
          {[prompt.hint ? `Hint: ${prompt.hint}` : null, triesLeft(left)]
            .filter(Boolean)
            .join(" · ")}
        </p>
      </div>

      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          className="size-4 accent-primary"
          checked={save}
          onChange={(e) => setSave(e.target.checked)}
        />
        Save for this account or bank
      </label>

      {save && (
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="flex flex-col gap-2 sm:col-span-2">
            <Label htmlFor={`${id}-for`}>Save for</Label>
            <NativeSelect
              id={`${id}-for`}
              value={choice ?? OTHER_BANK}
              disabled={accounts === null}
              onChange={(e) => setChoice(e.target.value)}
            >
              {active.length > 0 && (
                <optgroup label="One account or card">
                  {active.map((a) => (
                    <option key={a.id} value={`account:${a.id}`}>
                      {accountName(a)}
                      {a.last4 ? ` ••${a.last4}` : ""}
                    </option>
                  ))}
                </optgroup>
              )}
              {banks.length > 0 && (
                <optgroup label="All accounts at a bank">
                  {banks.map((b) => (
                    <option key={b} value={`bank:${b}`}>
                      {b}
                    </option>
                  ))}
                </optgroup>
              )}
              <option value={OTHER_BANK}>Another bank or company</option>
            </NativeSelect>
          </div>
          {(choice ?? OTHER_BANK) === OTHER_BANK && (
            <div className="flex flex-col gap-2 sm:col-span-2">
              <Label htmlFor={`${id}-bank`}>Bank or company</Label>
              <Input
                id={`${id}-bank`}
                value={otherBank}
                onChange={(e) => setOtherBank(e.target.value)}
                placeholder="Emirates NBD"
                maxLength={100}
                autoComplete="off"
              />
            </div>
          )}
          <div className="flex flex-col gap-2 sm:col-span-2">
            <Label htmlFor={`${id}-hint`}>Hint (optional)</Label>
            <Input
              id={`${id}-hint`}
              name="hint"
              placeholder="Date of birth, DDMMYYYY"
              maxLength={MAX_HINT}
              autoComplete="off"
            />
          </div>
        </div>
      )}

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      <div>
        <Button type="submit" size="sm" disabled={pending || !hydrated}>
          {pending && <Loader2 className="animate-spin" aria-hidden />}
          Open
        </Button>
      </div>
    </form>
  );
}
