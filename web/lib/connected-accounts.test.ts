import { describe, expect, it } from "vitest";

import {
  ADMIN_NOTE,
  lastSyncLabel,
  outcomeOf,
  parseConnectedAccount,
  parseConnectedAccounts,
  parseStartUrl,
  statusLabel,
  type ConnectedAccount,
} from "./connected-accounts";

const gmail: ConnectedAccount = {
  id: "c1",
  provider: "google",
  email: "asha@gmail.com",
  status: "connected",
  connectedAt: "2026-12-23T08:00:00Z",
  lastSyncAt: null,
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
