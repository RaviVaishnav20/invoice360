import { describe, expect, it } from "vitest";

import { describeAudit, formatWhen, parseAudit, parseUsers, type AuditEntry } from "./admin";

describe("parseUsers", () => {
  it("maps API rows and drops ones that don't fit", () => {
    const rows = [
      {
        id: "u1",
        email: "a@example.com",
        display_name: "Asha",
        role: "admin",
        status: "active",
        must_change_password: false,
        created_at: "2026-12-17T10:00:00Z",
      },
      { id: "u2", email: "b@example.com", role: "owner", status: "active" },
      null,
    ];
    expect(parseUsers(rows)).toEqual([
      {
        id: "u1",
        email: "a@example.com",
        displayName: "Asha",
        role: "admin",
        status: "active",
        mustChangePassword: false,
        createdAt: "2026-12-17T10:00:00Z",
      },
    ]);
    expect(parseUsers({ detail: "x" })).toEqual([]);
  });
});

describe("parseAudit", () => {
  it("maps entries", () => {
    expect(
      parseAudit([
        {
          id: "e1",
          at: "2026-12-17T10:00:00Z",
          action: "user.disable",
          actor_name: "Root",
          actor_email: "root@example.com",
          target_name: "Test User",
          target_email: "t@example.com",
          details: {},
        },
      ]),
    ).toEqual([
      {
        id: "e1",
        at: "2026-12-17T10:00:00Z",
        action: "user.disable",
        actorName: "Root",
        targetName: "Test User",
        details: {},
      },
    ]);
  });
});

describe("describeAudit", () => {
  const entry = (action: string, details: Record<string, unknown> = {}): AuditEntry => ({
    id: "e",
    at: "",
    action,
    actorName: "Root",
    targetName: "Test User",
    details,
  });

  it.each([
    [entry("user.create", { role: "user" }), "Root created Test User"],
    [entry("user.create", { role: "admin" }), "Root created Test User as an admin"],
    [entry("user.disable"), "Root disabled Test User"],
    [entry("user.enable"), "Root enabled Test User"],
    [entry("user.reset_password"), "Root reset the password of Test User"],
    [entry("user.role_change", { to: "admin" }), "Root changed the role of Test User to admin"],
    [entry("user.something_new"), "Root: user.something_new (Test User)"],
  ])("%#", (e, text) => {
    expect(describeAudit(e)).toBe(text);
  });
});

describe("formatWhen", () => {
  it("formats a timestamp and ignores bad input", () => {
    expect(formatWhen("2026-12-17T10:05:00Z")).toMatch(/17 Dec 2026/);
    expect(formatWhen("nope")).toBe("");
  });
});
