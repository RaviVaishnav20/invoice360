// Connected Google accounts (S-30.2): parsing the API's answers and the messages shown after
// Google sends the browser back to /settings?google=<result>&account=<id>.

import { timeAgo } from "./notifications";

export type ConnectionStatus = "connected" | "needs_reconnect";

export type ConnectedAccount = {
  id: string;
  provider: string;
  email: string;
  status: ConnectionStatus;
  connectedAt: string;
  lastSyncAt: string | null;
};

export const CONNECTED_ACCOUNTS_PATH = "/connected-accounts";
export const GOOGLE_START_PATH = "/oauth/google/start";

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
