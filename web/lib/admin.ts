import { callApi, type ApiResult } from "@/lib/api";
import { trimRate } from "@/lib/fx-rates";
import { announceViewAsChange } from "@/lib/tab-sync";
import type { Role } from "@/lib/user";

export type ManagedUser = {
  id: string;
  email: string;
  displayName: string;
  role: Role;
  status: "active" | "disabled";
  mustChangePassword: boolean;
  createdAt: string;
};

export type AuditEntry = {
  id: string;
  at: string;
  action: string;
  actorName: string;
  targetName: string | null;
  details: Record<string, unknown>;
};

/** `GET /admin/users` → ManagedUser[]; rows that don't fit are dropped. */
export function parseUsers(body: unknown): ManagedUser[] {
  if (!Array.isArray(body)) return [];
  return body.flatMap((u: Record<string, unknown>) => {
    if (typeof u?.id !== "string" || typeof u.email !== "string") return [];
    if (u.role !== "user" && u.role !== "admin") return [];
    if (u.status !== "active" && u.status !== "disabled") return [];
    return [
      {
        id: u.id,
        email: u.email,
        displayName: String(u.display_name ?? ""),
        role: u.role,
        status: u.status,
        mustChangePassword: u.must_change_password === true,
        createdAt: String(u.created_at ?? ""),
      },
    ];
  });
}

/** `GET /admin/audit` → AuditEntry[]. */
export function parseAudit(body: unknown): AuditEntry[] {
  if (!Array.isArray(body)) return [];
  return body.flatMap((e: Record<string, unknown>) => {
    if (typeof e?.id !== "string" || typeof e.action !== "string") return [];
    return [
      {
        id: e.id,
        at: String(e.at ?? ""),
        action: e.action,
        actorName: String(e.actor_name ?? ""),
        targetName: typeof e.target_name === "string" ? e.target_name : null,
        details: (e.details as Record<string, unknown>) ?? {},
      },
    ];
  });
}

/** A user's activity as the admin sees it (S-15.1): the same figures as their own Overview. */
export type UserOverview = {
  id: string;
  displayName: string;
  role: Role;
  status: "active" | "disabled";
  isDemo: boolean;
  invoiceCount: number;
  spendThisMonthAed: string;
  needsReview: number;
  lastUploadAt: string | null;
};

/** `GET /admin/users/overview` → UserOverview[]; rows that don't fit are dropped. */
export function parseUsersOverview(body: unknown): UserOverview[] {
  if (!Array.isArray(body)) return [];
  return body.flatMap((u: Record<string, unknown>) => {
    if (typeof u?.id !== "string" || !u.id) return [];
    if (u.role !== "user" && u.role !== "admin") return [];
    if (u.status !== "active" && u.status !== "disabled") return [];
    const spend = typeof u.spend_this_month_aed === "string" ? u.spend_this_month_aed : "0.00";
    return [
      {
        id: u.id,
        displayName: String(u.display_name ?? ""),
        role: u.role,
        status: u.status,
        isDemo: u.is_demo === true,
        invoiceCount: typeof u.invoice_count === "number" ? u.invoice_count : 0,
        spendThisMonthAed: spend,
        needsReview: typeof u.needs_review === "number" ? u.needs_review : 0,
        lastUploadAt: typeof u.last_upload_at === "string" ? u.last_upload_at : null,
      },
    ];
  });
}

/** A failed document as the admin sees it: who, where and why, never what (architecture §13). */
export type FailedDocument = {
  documentId: string;
  userName: string;
  stage: string | null;
  error: string | null;
  failedAt: string;
};

/** `GET /admin/failed-documents` → FailedDocument[]; rows that don't fit are dropped. */
export function parseFailedDocuments(body: unknown): FailedDocument[] {
  if (!Array.isArray(body)) return [];
  return body.flatMap((d: Record<string, unknown>) => {
    if (typeof d?.document_id !== "string" || !d.document_id) return [];
    return [
      {
        documentId: d.document_id,
        userName: String(d.user_name ?? ""),
        stage: typeof d.stage === "string" ? d.stage : null,
        error: typeof d.error === "string" ? d.error : null,
        failedAt: String(d.failed_at ?? ""),
      },
    ];
  });
}

const STAGE_NAMES: Record<string, string> = {
  preprocess: "Preparing",
  quality: "Quality check",
  triage: "Classifying",
  extract: "Reading",
  validate: "Checking totals",
};

/** "Failed at Reading (TimeoutError)", or "Failed" when the stage isn't known. */
export function describeFailure(doc: Pick<FailedDocument, "stage" | "error">): string {
  const stage = doc.stage ? (STAGE_NAMES[doc.stage] ?? doc.stage) : null;
  const where = stage ? `Failed at ${stage}` : "Failed";
  return doc.error ? `${where} (${doc.error})` : where;
}

/** One line describing an audit entry, e.g. "Ravi disabled Test User". */
export function describeAudit(entry: AuditEntry): string {
  const who = entry.actorName;
  const whom = entry.targetName ?? "a user";
  switch (entry.action) {
    case "user.create":
      return `${who} created ${whom}${entry.details.role === "admin" ? " as an admin" : ""}`;
    case "user.disable":
      return `${who} disabled ${whom}`;
    case "user.enable":
      return `${who} enabled ${whom}`;
    case "user.reset_password":
      return `${who} reset the password of ${whom}`;
    case "user.role_change":
      return `${who} changed the role of ${whom} to ${entry.details.to === "admin" ? "admin" : "user"}`;
    case "user.ai_budget":
      return entry.details.to
        ? `${who} set the monthly AI budget of ${whom} to AED ${entry.details.to}`
        : `${who} removed the monthly AI budget of ${whom}`;
    case "document.retry":
      return `${who} retried a failed document of ${whom}`;
    case "type.version_create":
      return `${who} created ${typeVersion(entry, "version")} from v${entry.details.from_version}`;
    case "type.activate":
      return `${who} activated ${typeVersion(entry, "to_version")}`;
    case "type.rollback":
      return `${who} rolled back ${typeVersion(entry, "from_version")} to ${rollbackTo(entry)}`;
    case "type.auto_activate":
      return `${who} switched on ${typeVersion(entry, "to_version")} after its background test`;
    case "type.auto_rollback":
      return `${who} rolled back ${typeVersion(entry, "from_version")} to ${rollbackTo(entry)}: ${entry.details.bad} of ${entry.details.window} documents needed review`;
    case "type.alias_add":
      return `${who} added the alias “${entry.details.alias}” to ${entry.details.key}`;
    case "type.alias_remove":
      return `${who} removed the alias “${entry.details.alias}” from ${entry.details.key}`;
    case "fx.rate_set":
      return `${who} set 1 ${entry.details.currency} = ${trimRate(String(entry.details.aed_per_unit))} AED for ${entry.details.rate_date}`;
    case "view_as.start":
      return `${who} started viewing as ${whom} (read-only)`;
    case "view_as.end":
      return `${who} stopped viewing as ${whom}${viewedFor(entry.details.duration_seconds)}`;
    case "fx.rate_delete":
      return `${who} removed the ${entry.details.currency} rate for ${entry.details.rate_date}`;
    default:
      return `${who}: ${entry.action}${entry.targetName ? ` (${entry.targetName})` : ""}`;
  }
}

/** " after 3 min" for a view-as that lasted `seconds`; "" when unknown. */
function viewedFor(seconds: unknown): string {
  if (typeof seconds !== "number" || seconds < 0) return "";
  if (seconds < 60) return ` after ${Math.round(seconds)} s`;
  return ` after ${Math.round(seconds / 60)} min`;
}

/** Start viewing a user's spending, read-only (S-15.2). */
export async function startViewAs(userId: string): Promise<ApiResult<unknown>> {
  const result = await callApi<unknown>("POST", "/admin/view-as", { user_id: userId });
  // The session changed for every tab: the others reload (S-36.10).
  if (result.ok) announceViewAsChange();
  return result;
}

/** Stop viewing as a user. */
export async function endViewAs(): Promise<ApiResult<unknown>> {
  const result = await callApi<unknown>("DELETE", "/admin/view-as");
  if (result.ok) announceViewAsChange();
  return result;
}

/** "amazon.ae.tax_invoice v2" from an audit entry of the Invoice types tab. */
function typeVersion(entry: AuditEntry, field: string): string {
  return `${entry.details.key} v${entry.details[field]}`;
}

/** "v2", or "generic" when no version stayed active (S-11.4). */
function rollbackTo(entry: AuditEntry): string {
  const to = entry.details.to_version;
  return typeof to === "number" ? `v${to}` : "generic";
}

/** "17 Dec 2026, 14:05" in the browser's time zone. */
export function formatWhen(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

// --- backups (REVIEW C1) ---

export type BackupStatus = { configured: boolean; lastBackupAt: string | null; overdue: boolean };

export function parseBackup(raw: unknown): BackupStatus {
  const r = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  return {
    configured: r.configured === true,
    lastBackupAt: typeof r.last_backup_at === "string" ? r.last_backup_at : null,
    overdue: r.overdue !== false,
  };
}

/** The admin console's warning about backups, or null when the last one is recent. */
export function backupWarning(status: BackupStatus, now: Date = new Date()): string | null {
  if (!status.configured) {
    return "Backups are off: all data is in one place. Set BACKUP_KEY (docs/setup/backup.md).";
  }
  if (status.lastBackupAt === null) return "No backup yet. Run make backup.";
  if (!status.overdue) return null;
  const days = Math.floor((now.getTime() - new Date(status.lastBackupAt).getTime()) / 86_400_000);
  return `Last backup was ${days} days ago. Check that the app is running, or run make backup.`;
}
