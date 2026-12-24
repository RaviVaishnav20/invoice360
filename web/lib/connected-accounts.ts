// Connected Google accounts (S-30.2): parsing the API's answers and the messages shown after
// Google sends the browser back to /settings?google=<result>&account=<id>. Reconnecting,
// disconnecting and the "needs reconnecting" banner (S-30.3). The Gmail sync status (S-32.3).

import { timeAgo } from "./notifications";

export type ConnectionStatus = "connected" | "needs_reconnect";
export type SyncStatus = "ok" | "failed";

export type ConnectedAccount = {
  id: string;
  provider: string;
  email: string;
  status: ConnectionStatus;
  connectedAt: string;
  lastSyncAt: string | null;
  /** How the last sync went; null before the first one. */
  syncStatus: SyncStatus | null;
  /** Why the last sync failed, to show. */
  syncError: string | null;
};

export const CONNECTED_ACCOUNTS_PATH = "/connected-accounts";
export const GOOGLE_START_PATH = "/oauth/google/start";
/** Settings → Connected accounts, where Reconnect and Disconnect are. */
export const SETTINGS_SECTION = "/settings#connected-accounts";
/** Sent on `window` when accounts change here (disconnect), so the banner reloads. */
export const CHANGED_EVENT = "connected-accounts-changed";

export type DocumentsChoice = "keep" | "delete";

/** The start call that reconnects `id`: Google's screen picks that address. */
export function reconnectPath(id: string): string {
  return `${GOOGLE_START_PATH}?account=${encodeURIComponent(id)}`;
}

export function disconnectPath(id: string, documents: DocumentsChoice): string {
  return `${CONNECTED_ACCOUNTS_PATH}/${encodeURIComponent(id)}?documents=${documents}`;
}

export function needingReconnect(accounts: readonly ConnectedAccount[]): ConnectedAccount[] {
  return accounts.filter((a) => a.status === "needs_reconnect");
}

/** The banner's text, or null when every account works. */
export function reconnectBannerText(accounts: readonly ConnectedAccount[]): string | null {
  const broken = needingReconnect(accounts);
  if (broken.length === 0) return null;
  if (broken.length === 1) return `Gmail needs reconnecting: ${broken[0].email}`;
  return `${broken.length} Gmail accounts need reconnecting`;
}

export function disconnectedMessage(email: string, documents: DocumentsChoice): string {
  return documents === "delete"
    ? `Disconnected ${email} and deleted its imported documents.`
    : `Disconnected ${email}. Imported documents were kept.`;
}

export const ADMIN_NOTE =
  "Your admin can see invoices imported from your Gmail, but not your emails.";

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

export function parseConnectedAccount(raw: unknown): ConnectedAccount {
  const r = (raw ?? {}) as Record<string, unknown>;
  return {
    id: str(r.id),
    provider: str(r.provider),
    email: str(r.email),
    status: r.status === "needs_reconnect" ? "needs_reconnect" : "connected",
    connectedAt: str(r.connected_at),
    lastSyncAt: typeof r.last_sync_at === "string" && r.last_sync_at ? r.last_sync_at : null,
    syncStatus: r.sync_status === "ok" || r.sync_status === "failed" ? r.sync_status : null,
    syncError: typeof r.sync_error === "string" && r.sync_error ? r.sync_error : null,
  };
}

export function parseConnectedAccounts(raw: unknown): ConnectedAccount[] {
  return Array.isArray(raw) ? raw.map(parseConnectedAccount) : [];
}

/** The Google address to go to, from the start call's answer; null if it isn't Google's. */
export function parseStartUrl(raw: unknown): string | null {
  const url = str((raw as { url?: unknown } | null)?.url);
  return url.startsWith("https://accounts.google.com/") ? url : null;
}

export function statusLabel(status: ConnectionStatus): string {
  return status === "needs_reconnect" ? "Needs reconnecting" : "Connected";
}

/** "Last sync 3 h ago", "Last sync just now", or "Not synced yet". */
export function lastSyncLabel(lastSyncAt: string | null, now: number): string {
  if (!lastSyncAt) return "Not synced yet";
  const ago = timeAgo(lastSyncAt, now);
  return `Last sync ${ago === "Just now" || !ago ? "just now" : ago}`;
}

/** The line under a connected account's sync: why the last sync failed, or null when it didn't. */
export function syncProblem(account: ConnectedAccount): string | null {
  if (account.status !== "connected" || account.syncStatus !== "failed") return null;
  return account.syncError ?? "The last sync failed. Sync tries again in a few minutes.";
}

export type Outcome = { ok: boolean; message: string };

const FAILURES: Record<string, string> = {
  denied: "Google wasn't connected: access was not allowed.",
  scope: "Google wasn't connected. Tick the Gmail permission on Google's screen and try again.",
  expired: "That Google sign-in expired. Click Connect Google to try again.",
  wrong_user: "That Google sign-in was started by another session. Click Connect Google again.",
  gmail_api_off:
    "Google couldn't be connected: the Gmail API is off in the Google Cloud project. Ask your admin to enable it (docs/setup/google.md, step 1).",
  failed: "Google couldn't be connected. Try again in a moment.",
  not_configured: "Google isn't set up yet. Ask your admin to follow docs/setup/google.md.",
};

/**
 * The message for `?google=<result>&account=<id>` once the list has loaded, or null when the
 * address has none. "Connected as you@gmail.com" names the account the callback connected.
 */
export function outcomeOf(search: string, accounts: readonly ConnectedAccount[]): Outcome | null {
  const params = new URLSearchParams(search);
  const result = params.get("google");
  if (!result) return null;
  if (result === "connected") {
    const account = accounts.find((a) => a.id === params.get("account"));
    return { ok: true, message: account ? `Connected as ${account.email}` : "Google connected." };
  }
  return { ok: false, message: FAILURES[result] ?? FAILURES.failed };
}
