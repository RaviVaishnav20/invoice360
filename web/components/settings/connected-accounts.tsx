"use client";

import { useCallback, useEffect, useState } from "react";
import { CircleAlert, CircleCheck, Loader2, Mail } from "lucide-react";

import { Button } from "@/components/ui/button";
import { callApi } from "@/lib/api";
import {
  ADMIN_NOTE,
  CONNECTED_ACCOUNTS_PATH,
  GOOGLE_START_PATH,
  lastSyncLabel,
  outcomeOf,
  parseConnectedAccounts,
  parseStartUrl,
  statusLabel,
  type ConnectedAccount,
  type Outcome,
} from "@/lib/connected-accounts";
import { useHydrated } from "@/lib/use-hydrated";

/**
 * Settings → Connected accounts (S-30.2): connect one or more Gmail accounts, and see each one's
 * status and last sync. Google sends the browser back to /settings?google=<result>; the result is
 * shown once, then taken out of the address.
 */
export function ConnectedAccountsSettings() {
  const [accounts, setAccounts] = useState<ConnectedAccount[] | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [loadedAt, setLoadedAt] = useState(0);
  const hydrated = useHydrated();

  const load = useCallback(async () => {
    const result = await callApi<unknown>("GET", CONNECTED_ACCOUNTS_PATH);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    const list = parseConnectedAccounts(result.data);
    setAccounts(list);
    setLoadedAt(Date.now());
    const back = outcomeOf(window.location.search, list);
    if (back) {
      setOutcome(back);
      const url = new URL(window.location.href);
      url.searchParams.delete("google");
      url.searchParams.delete("account");
      window.history.replaceState(window.history.state, "", url);
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loads once on mount
    void load();
  }, [load]);

  async function connect() {
    setPending(true);
    setError(null);
    setOutcome(null);
    const result = await callApi<unknown>("POST", GOOGLE_START_PATH);
    const url = result.ok ? parseStartUrl(result.data) : null;
    if (!url) {
      setPending(false);
      setError(result.ok ? "Google couldn't be connected. Try again in a moment." : result.message);
      return;
    }
    window.location.assign(url); // stays pending: the page is leaving for Google
  }

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted-foreground">
        Connect Gmail to import bills and receipts from your inbox. Access is read-only.{" "}
        {ADMIN_NOTE}
      </p>

      {outcome && (
        <p
          role={outcome.ok ? "status" : "alert"}
          className={
            outcome.ok
              ? "flex items-center gap-2 text-sm font-medium"
              : "flex items-center gap-2 text-sm text-destructive"
          }
        >
          {outcome.ok ? (
            <CircleCheck className="size-4 shrink-0 text-emerald-600" aria-hidden />
          ) : (
            <CircleAlert className="size-4 shrink-0" aria-hidden />
          )}
          {outcome.message}
        </p>
      )}

      {accounts === null ? (
        error ? null : (
          <div aria-busy="true" className="h-10 animate-pulse rounded-lg bg-muted" />
        )
      ) : accounts.length === 0 ? (
        <p className="text-sm text-muted-foreground">No accounts connected.</p>
      ) : (
        <ul aria-label="Connected accounts" className="flex flex-col divide-y rounded-lg border">
          {accounts.map((account) => (
            <li key={account.id} className="flex items-center gap-3 px-3 py-2">
              <Mail className="size-4 shrink-0 text-muted-foreground" aria-hidden />
              <div className="min-w-0">
                <p className="truncate text-sm font-medium">{account.email}</p>
                <p className="truncate text-xs text-muted-foreground">
                  <span className={account.status === "needs_reconnect" ? "text-destructive" : ""}>
                    {statusLabel(account.status)}
                  </span>
                  {" · "}
                  {lastSyncLabel(account.lastSyncAt, loadedAt)}
                </p>
              </div>
            </li>
          ))}
        </ul>
      )}

      <div>
        <Button type="button" onClick={connect} disabled={pending || !hydrated}>
          {pending && <Loader2 className="animate-spin" aria-hidden />}
          Connect Google
        </Button>
      </div>

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
