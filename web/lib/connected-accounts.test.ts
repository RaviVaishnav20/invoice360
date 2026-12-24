import { describe, expect, it } from "vitest";

import {
  ADMIN_NOTE,
  disconnectPath,
  disconnectedMessage,
  lastSyncLabel,
  needingReconnect,
  outcomeOf,
  parseConnectedAccount,
  parseConnectedAccounts,
  parseStartUrl,
  reconnectBannerText,
  reconnectPath,
  statusLabel,
  syncProblem,
  type ConnectedAccount,
} from "./connected-accounts";

const gmail: ConnectedAccount = {
  id: "c1",
  provider: "google",
  email: "asha@gmail.com",
  status: "connected",
  connectedAt: "2026-12-23T08:00:00Z",
  lastSyncAt: null,
  syncStatus: null,
  syncError: null,
};

describe("parseConnectedAccount", () => {
  it("reads the API's fields", () => {
    expect(
      parseConnectedAccount({
        id: "c1",
        provider: "google",
        email: "asha@gmail.com",
        status: "connected",
        connected_at: "2026-12-23T08:00:00Z",
        last_sync_at: null,
      }),
    ).toEqual(gmail);
  });

  it("reads the sync status (S-32.3)", () => {
    const failed = parseConnectedAccount({ sync_status: "failed", sync_error: "Gmail is busy." });
    expect([failed.syncStatus, failed.syncError]).toEqual(["failed", "Gmail is busy."]);
    expect(parseConnectedAccount({ sync_status: "odd" }).syncStatus).toBeNull();
  });

  it("keeps needs_reconnect and treats anything else as connected", () => {
    expect(parseConnectedAccount({ status: "needs_reconnect" }).status).toBe("needs_reconnect");
    expect(parseConnectedAccount({ status: "weird" }).status).toBe("connected");
  });

  it("returns an empty list for a non-list", () => {
    expect(parseConnectedAccounts(null)).toEqual([]);
    expect(parseConnectedAccounts([{ id: "x" }])).toHaveLength(1);
  });
});

describe("parseStartUrl", () => {
  it("accepts only Google's sign-in address", () => {
    const url = "https://accounts.google.com/o/oauth2/v2/auth?client_id=x";
    expect(parseStartUrl({ url })).toBe(url);
    expect(parseStartUrl({ url: "https://evil.example.com/" })).toBeNull();
    expect(parseStartUrl(null)).toBeNull();
  });
});

describe("labels", () => {
  it("names the status", () => {
    expect(statusLabel("connected")).toBe("Connected");
    expect(statusLabel("needs_reconnect")).toBe("Needs reconnecting");
  });

  it("says when the account last synced", () => {
    const now = Date.parse("2026-12-23T12:00:00Z");
    expect(lastSyncLabel(null, now)).toBe("Not synced yet");
    expect(lastSyncLabel("2026-12-23T09:00:00Z", now)).toBe("Last sync 3 h ago");
    expect(lastSyncLabel("2026-12-23T11:59:50Z", now)).toBe("Last sync just now");
  });

  it("tells the user what the admin can see", () => {
    expect(ADMIN_NOTE).toBe(
      "Your admin can see invoices imported from your Gmail, but not your emails.",
    );
  });
});

describe("syncProblem", () => {
  it("names a failed sync of a connected account only", () => {
    expect(syncProblem(gmail)).toBeNull();
    expect(syncProblem({ ...gmail, syncStatus: "ok" })).toBeNull();
    expect(syncProblem({ ...gmail, syncStatus: "failed", syncError: "Gmail is busy." })).toBe(
      "Gmail is busy.",
    );
    expect(syncProblem({ ...gmail, syncStatus: "failed" })).toBe(
      "The last sync failed. Sync tries again in a few minutes.",
    );
    // A broken account already says "Needs reconnecting".
    expect(
      syncProblem({ ...gmail, status: "needs_reconnect", syncStatus: "failed", syncError: "x" }),
    ).toBeNull();
  });
});

describe("outcomeOf", () => {
  it("is null without a result", () => {
    expect(outcomeOf("", [gmail])).toBeNull();
    expect(outcomeOf("?tab=x", [gmail])).toBeNull();
  });

  it("names the connected account", () => {
    expect(outcomeOf("?google=connected&account=c1", [gmail])).toEqual({
      ok: true,
      message: "Connected as asha@gmail.com",
    });
    expect(outcomeOf("?google=connected&account=zz", [gmail])).toEqual({
      ok: true,
      message: "Google connected.",
    });
  });

  it("explains each failure, and an unknown one as a failure", () => {
    expect(outcomeOf("?google=denied", [])?.ok).toBe(false);
    expect(outcomeOf("?google=scope", [])?.message).toMatch(/Tick the Gmail permission/);
    expect(outcomeOf("?google=expired", [])?.message).toMatch(/expired/);
    expect(outcomeOf("?google=wrong_user", [])?.message).toMatch(/another session/);
    expect(outcomeOf("?google=not_configured", [])?.message).toMatch(/docs\/setup\/google.md/);
    expect(outcomeOf("?google=gmail_api_off", [])?.message).toMatch(/Gmail API is off/);
    expect(outcomeOf("?google=???", [])).toEqual({
      ok: false,
      message: "Google couldn't be connected. Try again in a moment.",
    });
  });
});

describe("reconnecting and disconnecting (S-30.3)", () => {
  const broken = {
    ...gmail,
    id: "c2",
    email: "work@gmail.com",
    status: "needs_reconnect" as const,
  };

  it("names the one account that needs reconnecting", () => {
    expect(reconnectBannerText([gmail])).toBeNull();
    expect(reconnectBannerText([])).toBeNull();
    expect(reconnectBannerText([gmail, broken])).toBe("Gmail needs reconnecting: work@gmail.com");
    expect(needingReconnect([gmail, broken])).toEqual([broken]);
  });

  it("counts several accounts that need reconnecting", () => {
    expect(reconnectBannerText([broken, { ...broken, id: "c3" }])).toBe(
      "2 Gmail accounts need reconnecting",
    );
  });

  it("builds the reconnect and disconnect calls", () => {
    expect(reconnectPath("c 1")).toBe("/oauth/google/start?account=c%201");
    expect(disconnectPath("c1", "keep")).toBe("/connected-accounts/c1?documents=keep");
    expect(disconnectPath("c1", "delete")).toBe("/connected-accounts/c1?documents=delete");
  });

  it("says what disconnect did with the documents", () => {
    expect(disconnectedMessage("a@gmail.com", "keep")).toBe(
      "Disconnected a@gmail.com. Imported documents were kept.",
    );
    expect(disconnectedMessage("a@gmail.com", "delete")).toBe(
      "Disconnected a@gmail.com and deleted its imported documents.",
    );
  });
});
