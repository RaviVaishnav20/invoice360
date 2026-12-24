import { describe, expect, it } from "vitest";

import {
  backupWarning,
  describeAudit,
  describeFailure,
  formatWhen,
  parseAudit,
  parseFailedDocuments,
  parseUsers,
  parseBackup,
  parseUsersOverview,
  type AuditEntry,
} from "./admin";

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
    [entry("document.retry"), "Root retried a failed document of Test User"],
    [
      entry("user.ai_budget", { from: null, to: "25.50" }),
      "Root set the monthly AI budget of Test User to AED 25.50",
    ],
    [
      entry("user.ai_budget", { from: "25.50", to: null }),
      "Root removed the monthly AI budget of Test User",
    ],
    [
      entry("type.version_create", { key: "amazon.ae.tax_invoice", version: 2, from_version: 1 }),
      "Root created amazon.ae.tax_invoice v2 from v1",
    ],
    [
      entry("type.activate", { key: "amazon.ae.tax_invoice", from_version: 1, to_version: 2 }),
      "Root activated amazon.ae.tax_invoice v2",
    ],
    [
      entry("type.rollback", { key: "amazon.ae.tax_invoice", from_version: 2, to_version: 1 }),
      "Root rolled back amazon.ae.tax_invoice v2 to v1",
    ],
    [
      entry("type.rollback", {
        key: "spinneysae.ae.tax_invoice",
        from_version: 1,
        to_version: null,
      }),
      "Root rolled back spinneysae.ae.tax_invoice v1 to generic",
    ],
    [
      entry("type.auto_activate", { key: "spinneysae.ae.tax_invoice", to_version: 1 }),
      "Root switched on spinneysae.ae.tax_invoice v1 after its background test",
    ],
    [
      entry("type.auto_rollback", {
        key: "spinneysae.ae.tax_invoice",
        from_version: 1,
        to_version: null,
        bad: 6,
        window: 20,
      }),
      "Root rolled back spinneysae.ae.tax_invoice v1 to generic: 6 of 20 documents needed review",
    ],
    [
      entry("type.alias_add", { key: "amazon.ae.tax_invoice", alias: "Souq" }),
      "Root added the alias “Souq” to amazon.ae.tax_invoice",
    ],
    [
      entry("type.alias_remove", { key: "amazon.ae.tax_invoice", alias: "Souq" }),
      "Root removed the alias “Souq” from amazon.ae.tax_invoice",
    ],
    [
      entry("fx.rate_set", {
        currency: "PKR",
        rate_date: "2024-03-08",
        aed_per_unit: "0.0132000000",
      }),
      "Root set 1 PKR = 0.0132 AED for 2024-03-08",
    ],
    [
      entry("fx.rate_delete", { currency: "PKR", rate_date: "2024-03-08" }),
      "Root removed the PKR rate for 2024-03-08",
    ],
    [entry("view_as.start"), "Root started viewing as Test User (read-only)"],
    [
      entry("view_as.end", { duration_seconds: 42 }),
      "Root stopped viewing as Test User after 42 s",
    ],
    [
      entry("view_as.end", { duration_seconds: 185 }),
      "Root stopped viewing as Test User after 3 min",
    ],
    [entry("view_as.end"), "Root stopped viewing as Test User"],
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

describe("parseFailedDocuments", () => {
  it("maps API rows and drops ones that don't fit", () => {
    const rows = [
      {
        document_id: "d1",
        user_id: "u1",
        user_name: "Asha",
        stage: "quality",
        error: "RuntimeError",
        failed_at: "2026-12-17T10:00:00Z",
      },
      { document_id: "d2", user_name: "Ben", stage: null, error: null },
      { user_name: "No id" },
      null,
    ];
    expect(parseFailedDocuments(rows)).toEqual([
      {
        documentId: "d1",
        userName: "Asha",
        stage: "quality",
        error: "RuntimeError",
        failedAt: "2026-12-17T10:00:00Z",
      },
      { documentId: "d2", userName: "Ben", stage: null, error: null, failedAt: "" },
    ]);
    expect(parseFailedDocuments({ items: [] })).toEqual([]);
  });
});

describe("describeFailure", () => {
  it.each([
    [{ stage: "extract", error: "TimeoutError" }, "Failed at Reading (TimeoutError)"],
    [{ stage: "new_stage", error: null }, "Failed at new_stage"],
    [{ stage: null, error: "ValueError" }, "Failed (ValueError)"],
    [{ stage: null, error: null }, "Failed"],
  ])("%#", (doc, text) => {
    expect(describeFailure(doc)).toBe(text);
  });
});

describe("parseUsersOverview", () => {
  it("reads each user's figures", () => {
    const rows = parseUsersOverview([
      {
        id: "u1",
        display_name: "Asha",
        email: "asha@example.com",
        role: "user",
        status: "active",
        is_demo: true,
        invoice_count: 4,
        spend_this_month_aed: "150.15",
        needs_review: 1,
        last_upload_at: "2026-12-15T08:00:00Z",
      },
    ]);
    expect(rows).toEqual([
      {
        id: "u1",
        displayName: "Asha",
        role: "user",
        status: "active",
        isDemo: true,
        invoiceCount: 4,
        spendThisMonthAed: "150.15",
        needsReview: 1,
        lastUploadAt: "2026-12-15T08:00:00Z",
      },
    ]);
  });

  it("fills in a user with no activity and drops rows that don't fit", () => {
    const rows = parseUsersOverview([
      { id: "u2", display_name: "Idle", role: "user", status: "disabled", last_upload_at: null },
      { id: "u3", role: "owner", status: "active" },
      null,
    ]);
    expect(rows).toEqual([
      {
        id: "u2",
        displayName: "Idle",
        role: "user",
        status: "disabled",
        isDemo: false,
        invoiceCount: 0,
        spendThisMonthAed: "0.00",
        needsReview: 0,
        lastUploadAt: null,
      },
    ]);
    expect(parseUsersOverview({})).toEqual([]);
  });
});

describe("backup warning (REVIEW C1)", () => {
  const now = new Date("2026-12-24T10:00:00Z");

  it("reads the API", () => {
    expect(
      parseBackup({ configured: true, last_backup_at: "2026-12-20T08:00:00Z", overdue: false }),
    ).toEqual({ configured: true, lastBackupAt: "2026-12-20T08:00:00Z", overdue: false });
    expect(parseBackup({})).toEqual({ configured: false, lastBackupAt: null, overdue: true });
  });

  it("warns when there is no backup", () => {
    expect(backupWarning({ configured: false, lastBackupAt: null, overdue: true }, now)).toBe(
      "Backups are off: all data is in one place. Set BACKUP_KEY (docs/setup/backup.md).",
    );
    expect(backupWarning({ configured: true, lastBackupAt: null, overdue: true }, now)).toBe(
      "No backup yet. Run make backup.",
    );
  });

  it("warns when the last backup is overdue, else says nothing", () => {
    const stale = { configured: true, lastBackupAt: "2026-12-10T10:00:00Z", overdue: true };
    expect(backupWarning(stale, now)).toBe(
      "Last backup was 14 days ago. Check that the app is running, or run make backup.",
    );
    const fresh = { configured: true, lastBackupAt: "2026-12-20T10:00:00Z", overdue: false };
    expect(backupWarning(fresh, now)).toBeNull();
  });
});
