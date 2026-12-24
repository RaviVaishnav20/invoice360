"use client";

import { useCallback, useEffect, useState } from "react";
import { CircleAlert, CircleCheck, Loader2, Mail, RefreshCw } from "lucide-react";

import { Button } from "@/components/ui/button";
import { callApi } from "@/lib/api";
import {
  ADMIN_NOTE,
  CHANGED_EVENT,
  CONNECTED_ACCOUNTS_PATH,
  GOOGLE_START_PATH,
  disconnectPath,
  disconnectedMessage,
  lastSyncLabel,
  syncProblem,
  outcomeOf,
  parseConnectedAccounts,
  parseStartUrl,
  reconnectPath,
  statusLabel,
  type ConnectedAccount,
  type DocumentsChoice,
  type Outcome,
} from "@/lib/connected-accounts";
import { useHydrated } from "@/lib/use-hydrated";

/**
 * Settings → Connected accounts (S-30.2): connect one or more Gmail accounts, and see each one's
 * status and last sync. Google sends the browser back to /settings?google=<result>; the result is
 * shown once, then taken out of the address. Each account can be reconnected (Google's screen
 * picks its address) or disconnected, keeping or deleting its imported documents (S-30.3).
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

  async function connect(path: string = GOOGLE_START_PATH) {
    setPending(true);
    setError(null);
    setOutcome(null);
    const result = await callApi<unknown>("POST", path);
    const url = result.ok ? parseStartUrl(result.data) : null;
    if (!url) {
      setPending(false);
      setError(result.ok ? "Google couldn't be connected. Try again in a moment." : result.message);
      return;
    }
    window.location.assign(url); // stays pending: the page is leaving for Google
  }

  async function disconnect(account: ConnectedAccount, documents: DocumentsChoice) {
    setPending(true);
    setError(null);
    setOutcome(null);
    const result = await callApi<unknown>("DELETE", disconnectPath(account.id, documents));
    setPending(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    setOutcome({ ok: true, message: disconnectedMessage(account.email, documents) });
    setAccounts((list) => (list ?? []).filter((a) => a.id !== account.id));
    window.dispatchEvent(new Event(CHANGED_EVENT));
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
            <AccountRow
              key={account.id}
              account={account}
              loadedAt={loadedAt}
              disabled={pending || !hydrated}
              onReconnect={() => void connect(reconnectPath(account.id))}
              onDisconnect={(documents) => disconnect(account, documents)}
            />
          ))}
        </ul>
      )}

      <div>
        <Button type="button" onClick={() => void connect()} disabled={pending || !hydrated}>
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

function AccountRow({
  account,
  loadedAt,
  disabled,
  onReconnect,
  onDisconnect,
}: {
  account: ConnectedAccount;
  loadedAt: number;
  disabled: boolean;
  onReconnect: () => void;
  onDisconnect: (documents: DocumentsChoice) => Promise<void>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [documents, setDocuments] = useState<DocumentsChoice>("keep");
  const broken = account.status === "needs_reconnect";
  const problem = syncProblem(account);
  const name = `documents-${account.id}`;

  return (
    <li className="flex flex-col gap-3 px-3 py-2" aria-label={account.email}>
      <div className="flex flex-wrap items-center gap-3">
        <Mail className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium">{account.email}</p>
          <p className="text-xs text-muted-foreground">
            <span className={broken ? "text-destructive" : ""}>{statusLabel(account.status)}</span>
            {" · "}
            {lastSyncLabel(account.lastSyncAt, loadedAt)}
          </p>
          {problem && (
            <p className="text-xs text-destructive" data-testid="sync-problem">
              {problem}
            </p>
          )}
        </div>
        {!confirming && (
          <div className="flex gap-2">
            {broken && (
              <Button type="button" size="sm" onClick={onReconnect} disabled={disabled}>
                <RefreshCw aria-hidden />
                Reconnect
              </Button>
            )}
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => setConfirming(true)}
              disabled={disabled}
            >
              Disconnect
            </Button>
          </div>
        )}
      </div>

      {confirming && (
        <fieldset
          className="flex flex-col gap-2 rounded-md border bg-muted/40 p-3"
          data-testid="disconnect-confirm"
        >
          <legend className="sr-only">Disconnect {account.email}</legend>
          <p className="text-sm">
            Disconnect {account.email}? Google access is removed and the app stops reading this
            inbox.
          </p>
          <label className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              className="mt-0.5"
              name={name}
              checked={documents === "keep"}
              onChange={() => setDocuments("keep")}
            />
            Keep imported documents
          </label>
          <label className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              className="mt-0.5"
              name={name}
              checked={documents === "delete"}
              onChange={() => setDocuments("delete")}
            />
            Delete imported documents and their invoices
          </label>
          <div className="flex gap-2 pt-1">
            <Button
              type="button"
              size="sm"
              variant={documents === "delete" ? "destructive" : "default"}
              disabled={disabled}
              onClick={() =>
                void onDisconnect(documents).finally(() => {
                  setConfirming(false);
                  setDocuments("keep");
                })
              }
            >
              {disabled && <Loader2 className="animate-spin" aria-hidden />}
              Disconnect
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={disabled}
              onClick={() => {
                setConfirming(false);
                setDocuments("keep");
              }}
            >
              Cancel
            </Button>
          </div>
        </fieldset>
      )}
    </li>
  );
}
